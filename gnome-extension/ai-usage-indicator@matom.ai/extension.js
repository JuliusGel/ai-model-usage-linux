/* AI Usage Indicator — GNOME Shell panel widget.
 *
 * Pure presentation + quick plan management: reads ~/.cache/ai-usage-indicator/state.json
 * and plans.json (written by the Python backend service), renders each provider inline as
 * [icon][bar][percent], and invokes `ai-usage-indicator plans ...` to add/remove plans.
 * It never talks to any provider API itself.
 */

import St from 'gi://St';
import Clutter from 'gi://Clutter';
import GObject from 'gi://GObject';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const CACHE_DIR = GLib.build_filenamev(
    [GLib.get_user_cache_dir(), 'ai-usage-indicator']);
const STATE_PATH = GLib.build_filenamev([CACHE_DIR, 'state.json']);
const PLANS_PATH = GLib.build_filenamev([CACHE_DIR, 'plans.json']);

const TRACK_WIDTH = 46; // px; fill width is a fraction of this (panel chip)
const MENU_TRACK_WIDTH = 220; // px; fill width is a fraction of this (details popup)
const REREAD_SECONDS = 15; // fallback poll + refreshes the "updated ago" text

const PRESSURE_COLOR = {
    'normal': '#2ecc71',
    'warning': '#f1c40f',
    'near-limit': '#e74c3c',
    'unknown': '#95a5a6',
};

const DEFAULT_CATALOG = [
    {type: 'claude', default_id: 'claude', display_name: 'Claude'},
    {type: 'codex', default_id: 'codex', display_name: 'Codex'},
    {type: 'grok', default_id: 'grok', display_name: 'Grok'},
    {type: 'antigravity', default_id: 'antigravity', display_name: 'Antigravity'},
    {type: 'mock', default_id: 'mock', display_name: 'Mock'},
];

function resolveBackendCli() {
    const localBin = GLib.build_filenamev(
        [GLib.get_home_dir(), '.local', 'bin', 'ai-usage-indicator']);
    if (GLib.file_test(localBin, GLib.FileTest.IS_EXECUTABLE))
        return localBin;
    return 'ai-usage-indicator';
}

const AiUsagePanel = GObject.registerClass(
class AiUsagePanel extends PanelMenu.Button {
    _init(extPath, openPrefs) {
        super._init(0.0, 'AI Usage Indicator', false);
        this._extPath = extPath;
        this._openPrefs = openPrefs;

        this._panelBox = new St.BoxLayout({
            style_class: 'aui-panel',
            y_align: Clutter.ActorAlign.CENTER,
        });
        this.add_child(this._panelBox);

        this._state = null;
        this._plans = null;

        // React instantly to backend writes, plus a slow poll as a fallback.
        this._monitor = Gio.File.new_for_path(STATE_PATH)
            .monitor(Gio.FileMonitorFlags.NONE, null);
        this._monitorId = this._monitor.connect('changed', () => this._reload());

        this._plansMonitor = Gio.File.new_for_path(PLANS_PATH)
            .monitor(Gio.FileMonitorFlags.NONE, null);
        this._plansMonitorId = this._plansMonitor.connect('changed', () => this._reload());

        this._timeoutId = GLib.timeout_add_seconds(
            GLib.PRIORITY_DEFAULT, REREAD_SECONDS, () => {
                this._reload();
                return GLib.SOURCE_CONTINUE;
            });

        this._reload();
    }

    _readJson(path) {
        try {
            const [ok, bytes] = GLib.file_get_contents(path);
            if (!ok)
                return null;
            const text = new TextDecoder().decode(bytes);
            return JSON.parse(text);
        } catch (_e) {
            return null;
        }
    }

    _configuredPlans() {
        if (this._plans && Array.isArray(this._plans.providers))
            return this._plans.providers;
        if (this._state && Array.isArray(this._state.providers)) {
            return this._state.providers.map(p => ({
                id: p.id,
                type: p.id,
                display_name: p.display_name,
            }));
        }
        return [];
    }

    _catalog() {
        if (this._plans && Array.isArray(this._plans.catalog) && this._plans.catalog.length > 0)
            return this._plans.catalog;
        return DEFAULT_CATALOG;
    }

    _providerTypeFor(id) {
        const match = this._configuredPlans().find(p => p.id === id);
        return match ? match.type : null;
    }

    // Provider icon (icons/<id>.svg, falling back to icons/<type>.svg for custom ids),
    // else fall back to the initial letter. BytesIcon avoids St.TextureCache's path+size
    // raster, which can keep a stale 16px tray icon after the SVG on disk has changed.
    _makeIcon(provider, size, styleClass) {
        const candidates = [provider.id];
        const ptype = this._providerTypeFor(provider.id);
        if (ptype && ptype !== provider.id)
            candidates.push(ptype);

        for (const name of candidates) {
            if (!name)
                continue;
            const iconPath = GLib.build_filenamev([this._extPath, 'icons', `${name}.svg`]);
            if (this._extPath && GLib.file_test(iconPath, GLib.FileTest.EXISTS)) {
                let gicon;
                try {
                    const [, contents] = GLib.file_get_contents(iconPath);
                    gicon = Gio.BytesIcon.new(GLib.Bytes.new(contents));
                } catch (_e) {
                    gicon = Gio.icon_new_for_string(iconPath);
                }
                return new St.Icon({
                    gicon,
                    style_class: 'aui-icon',
                    icon_size: size,
                    y_align: Clutter.ActorAlign.CENTER,
                });
            }
        }
        const initial = (provider.display_name || '?').substring(0, 1).toUpperCase();
        return new St.Label({
            text: initial,
            style_class: styleClass,
            y_align: Clutter.ActorAlign.CENTER,
        });
    }

    // A rounded track with a pressure-colored fill sized to `pct` (0-100, or null).
    _makeBar(pct, color, trackWidth, trackClass, fillClass) {
        const track = new St.BoxLayout({
            style_class: trackClass,
            y_align: Clutter.ActorAlign.CENTER,
        });
        const fillWidth = pct === null
            ? 0
            : Math.round(trackWidth * Math.max(0, Math.min(100, pct)) / 100);
        const fill = new St.Widget({style_class: fillClass});
        fill.set_style(`background-color: ${color}; width: ${fillWidth}px;`);
        track.add_child(fill);
        return track;
    }

    // Percent when the plan API reports one; otherwise the compact label
    // (e.g. "$2.89" from a local Grok spend fallback).
    _glanceText(provider) {
        if (provider.error)
            return '!';
        if (Number.isFinite(provider.percent))
            return `${provider.percent}%`;
        const label = provider.label || '';
        const compact = label.split('\n')[0].split(' · ')[0].trim();
        return compact || '—';
    }

    _makeChip(provider) {
        const chip = new St.BoxLayout({
            style_class: 'aui-chip',
            y_align: Clutter.ActorAlign.CENTER,
        });

        chip.add_child(this._makeIcon(provider, 18, 'aui-name'));

        const color = PRESSURE_COLOR[provider.pressure] || PRESSURE_COLOR['unknown'];
        const pct = Number.isFinite(provider.percent) ? provider.percent : null;

        chip.add_child(this._makeBar(pct, color, TRACK_WIDTH, 'aui-track', 'aui-fill'));

        chip.add_child(new St.Label({
            text: this._glanceText(provider),
            style_class: 'aui-pct',
            y_align: Clutter.ActorAlign.CENTER,
        }));

        return chip;
    }

    _hasState() {
        return Boolean(this._state && this._state.updated_at);
    }

    _rebuildPanel() {
        this._panelBox.destroy_all_children();

        if (!this._state || !this._state.providers || this._state.providers.length === 0) {
            this._panelBox.add_child(new St.Label({
                text: this._hasState() ? 'AI +' : 'AI …',
                style_class: 'aui-name',
                y_align: Clutter.ActorAlign.CENTER,
            }));
            return;
        }
        for (const provider of this._state.providers)
            this._panelBox.add_child(this._makeChip(provider));
    }

    _agoText() {
        if (!this._state || !this._state.updated_at)
            return 'never updated';
        const now = Math.floor(GLib.get_real_time() / 1e6);
        const secs = Math.max(0, now - this._state.updated_at);
        if (secs < 60)
            return `updated ${secs}s ago`;
        if (secs < 3600)
            return `updated ${Math.round(secs / 60)}m ago`;
        return `updated ${Math.round(secs / 3600)}h ago`;
    }

    // One details-popup row per provider: icon + name + colored %, a wide bar,
    // and the breakdown / reset text underneath.
    _makeProviderItem(provider) {
        const item = new PopupMenu.PopupBaseMenuItem({
            activate: false,
            hover: false,
            can_focus: false,
        });
        item.setSensitive(false);

        const color = PRESSURE_COLOR[provider.pressure] || PRESSURE_COLOR['unknown'];
        const pct = Number.isFinite(provider.percent) ? provider.percent : null;

        const box = new St.BoxLayout({
            style_class: 'aui-menu-provider',
            vertical: true,
            x_expand: true,
        });

        const header = new St.BoxLayout({style_class: 'aui-menu-header', x_expand: true});
        header.add_child(this._makeIcon(provider, 18, 'aui-menu-name'));
        header.add_child(new St.Label({
            text: provider.display_name,
            style_class: 'aui-menu-name',
            y_align: Clutter.ActorAlign.CENTER,
            x_expand: true,
        }));
        const pctLabel = new St.Label({
            text: this._glanceText(provider),
            style_class: 'aui-menu-pct',
            y_align: Clutter.ActorAlign.CENTER,
        });
        pctLabel.set_style(`color: ${color};`);
        header.add_child(pctLabel);
        box.add_child(header);

        box.add_child(this._makeBar(
            pct, color, MENU_TRACK_WIDTH, 'aui-menu-track', 'aui-menu-fill'));

        // The breakdown (e.g. "5h 2% · wk 25%", or multi-row per family) or error message.
        const sub = provider.error || provider.label;
        if (sub) {
            for (const line of String(sub).split('\n')) {
                box.add_child(new St.Label({
                    text: line,
                    style_class: 'aui-menu-sub',
                }));
            }
        }
        if (provider.reset_text) {
            box.add_child(new St.Label({
                text: provider.reset_text,
                style_class: 'aui-menu-sub',
            }));
        }

        item.add_child(box);
        return item;
    }

    _buildManagePlansSubmenu() {
        const submenu = new PopupMenu.PopupSubMenuMenuItem('Manage plans');
        const configured = this._configuredPlans();
        const catalog = this._catalog();
        const shownIds = new Set();

        // One toggle per built-in real provider (Claude, Codex, Grok, Antigravity).
        for (const spec of catalog) {
            if (spec.type === 'mock')
                continue;
            const match = configured.find(p => p.id === spec.default_id)
                || configured.find(p => p.type === spec.type);
            if (match)
                shownIds.add(match.id);

            const toggle = new PopupMenu.PopupSwitchMenuItem(
                match ? match.display_name : spec.display_name,
                Boolean(match));
            toggle.connect('toggled', (_item, state) => {
                if (state)
                    this._runBackend(['plans', 'add', spec.type]);
                else if (match)
                    this._runBackend(['plans', 'remove', match.id]);
            });
            submenu.menu.addMenuItem(toggle);
        }

        // Any extra/custom plans (second accounts, custom ids, mock) can also be toggled off.
        const extras = configured.filter(p => !shownIds.has(p.id));
        if (extras.length > 0) {
            submenu.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
            for (const extra of extras) {
                const label = extra.display_name && extra.display_name !== extra.id
                    ? `${extra.display_name} (${extra.id})`
                    : extra.id;
                const toggle = new PopupMenu.PopupSwitchMenuItem(label, true);
                toggle.connect('toggled', (_item, state) => {
                    if (!state)
                        this._runBackend(['plans', 'remove', extra.id]);
                });
                submenu.menu.addMenuItem(toggle);
            }
        }

        if (this._openPrefs) {
            submenu.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
            const prefsItem = new PopupMenu.PopupMenuItem('Custom plans & options…');
            prefsItem.connect('activate', () => this._openPrefs());
            submenu.menu.addMenuItem(prefsItem);
        }

        return submenu;
    }

    _rebuildMenu() {
        this.menu.removeAll();

        if (!this._hasState()) {
            const item = new PopupMenu.PopupMenuItem('Backend not running');
            item.setSensitive(false);
            this.menu.addMenuItem(item);
            const hint = new PopupMenu.PopupMenuItem('Start: systemctl --user start ai-usage-indicator');
            hint.setSensitive(false);
            this.menu.addMenuItem(hint);
        } else if (!this._state.providers || this._state.providers.length === 0) {
            const item = new PopupMenu.PopupMenuItem('No AI plans configured');
            item.setSensitive(false);
            this.menu.addMenuItem(item);
            const hint = new PopupMenu.PopupMenuItem('Use Manage plans below to add one');
            hint.setSensitive(false);
            this.menu.addMenuItem(hint);
        } else {
            for (const provider of this._state.providers)
                this.menu.addMenuItem(this._makeProviderItem(provider));
        }

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        this.menu.addMenuItem(this._buildManagePlansSubmenu());

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        const ago = new PopupMenu.PopupMenuItem(this._agoText());
        ago.setSensitive(false);
        this.menu.addMenuItem(ago);

        const refresh = new PopupMenu.PopupMenuItem('Refresh now');
        refresh.connect('activate', () => this._refreshNow());
        this.menu.addMenuItem(refresh);

        if (this._openPrefs) {
            const prefs = new PopupMenu.PopupMenuItem('Preferences…');
            prefs.connect('activate', () => this._openPrefs());
            this.menu.addMenuItem(prefs);
        }
    }

    _runBackend(args) {
        try {
            const proc = Gio.Subprocess.new(
                [resolveBackendCli(), ...args],
                Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE);
            proc.wait_async(null, () => this._reload());
        } catch (e) {
            logError(e, `ai-usage-indicator: could not run "${args.join(' ')}"`);
        }
    }

    _refreshNow() {
        // Ask the backend for a one-shot fetch; the file monitor picks up the new state.
        this._runBackend(['--once']);
    }

    _reload() {
        this._state = this._readJson(STATE_PATH);
        this._plans = this._readJson(PLANS_PATH);
        this._rebuildPanel();
        this._rebuildMenu();
    }

    destroy() {
        if (this._timeoutId) {
            GLib.Source.remove(this._timeoutId);
            this._timeoutId = null;
        }
        if (this._monitor) {
            if (this._monitorId)
                this._monitor.disconnect(this._monitorId);
            this._monitor.cancel();
            this._monitor = null;
        }
        if (this._plansMonitor) {
            if (this._plansMonitorId)
                this._plansMonitor.disconnect(this._plansMonitorId);
            this._plansMonitor.cancel();
            this._plansMonitor = null;
        }
        super.destroy();
    }
});

export default class AiUsageIndicatorExtension extends Extension {
    enable() {
        console.log('[ai-usage-indicator] enable build=4 (manage plans + prefs)');
        this._indicator = new AiUsagePanel(this.path, () => this.openPreferences());
        // position 0 in the right box → leftmost in the tray, so later-added
        // items (which append) stay to our right.
        Main.panel.addToStatusArea(this.uuid, this._indicator, 0, 'right');
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
    }
}
