/* AI Usage Indicator — GNOME Shell extension preferences (GTK4 / Libadwaita).
 *
 * Manages configured AI usage plans in ~/.config/ai-usage-indicator/config.toml via
 * `ai-usage-indicator plans ...` so all TOML escaping, validation, 0600 permissions,
 * and state.json/plans.json updates stay in the Python backend.
 */

import Adw from 'gi://Adw';
import Gtk from 'gi://Gtk';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

function resolveBackendCli() {
    const localBin = GLib.build_filenamev(
        [GLib.get_home_dir(), '.local', 'bin', 'ai-usage-indicator']);
    if (GLib.file_test(localBin, GLib.FileTest.IS_EXECUTABLE))
        return localBin;
    return 'ai-usage-indicator';
}

function escapeMarkup(text) {
    return GLib.markup_escape_text(String(text ?? ''), -1);
}

function runBackend(args, stdinText = null) {
    return new Promise(resolve => {
        try {
            let flags = Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE;
            if (stdinText !== null)
                flags |= Gio.SubprocessFlags.STDIN_PIPE;

            const proc = Gio.Subprocess.new([resolveBackendCli(), ...args], flags);
            proc.communicate_utf8_async(stdinText, null, (p, res) => {
                try {
                    const [, stdout, stderr] = p.communicate_utf8_finish(res);
                    const ok = p.get_successful();
                    resolve({
                        ok,
                        stdout: stdout || '',
                        stderr: (stderr || '').trim(),
                    });
                } catch (e) {
                    resolve({ok: false, stdout: '', stderr: String(e)});
                }
            });
        } catch (e) {
            resolve({ok: false, stdout: '', stderr: String(e)});
        }
    });
}

export default class AiUsagePreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        window.set_default_size(580, 680);

        const page = new Adw.PreferencesPage({
            title: 'AI Usage Plans',
            icon_name: 'preferences-system-symbolic',
        });
        window.add(page);

        const activeGroup = new Adw.PreferencesGroup({
            title: 'Active Plans',
            description: 'Plans polled by the backend and shown in the top bar.',
        });
        page.add(activeGroup);

        const addGroup = new Adw.PreferencesGroup({
            title: 'Add a Plan',
            description: 'Add built-in providers or configure additional accounts and options.',
        });
        page.add(addGroup);

        const refreshGroup = new Adw.PreferencesGroup({
            title: 'Refresh',
            description: 'Controls how often the background service polls your active plans.',
        });
        page.add(refreshGroup);

        let activeRows = [];
        let addRows = [];
        let refreshRows = [];
        let busy = false;

        const clearRows = (group, list) => {
            for (const row of list)
                group.remove(row);
            list.length = 0;
        };

        const toast = msg => {
            window.add_toast(new Adw.Toast({title: String(msg), timeout: 3}));
        };

        const runMutation = async (args, stdinPayload, successMsg) => {
            if (busy)
                return;
            busy = true;
            try {
                const stdinText = stdinPayload ? JSON.stringify(stdinPayload) : null;
                const result = await runBackend(args, stdinText);
                if (!result.ok) {
                    toast(result.stderr || 'Command failed');
                } else {
                    toast(successMsg);
                }
            } finally {
                busy = false;
                await reload();
            }
        };

        const buildActiveGroup = data => {
            clearRows(activeGroup, activeRows);

            const catalogByType = new Map(
                (data.catalog || []).map(item => [item.type, item]));
            const providers = data.providers || [];

            if (providers.length === 0) {
                const empty = new Adw.ActionRow({
                    title: 'No active plans',
                    subtitle: 'Add a provider below to start tracking usage.',
                });
                activeGroup.add(empty);
                activeRows.push(empty);
                return;
            }

            for (const plan of providers) {
                const spec = catalogByType.get(plan.type);
                const subParts = [plan.id];
                if (plan.type && plan.type !== plan.id)
                    subParts.push(plan.type);
                if (plan.has_management_key)
                    subParts.push('management key saved');

                const expander = new Adw.ExpanderRow({
                    title: escapeMarkup(plan.display_name || plan.id),
                    subtitle: escapeMarkup(subParts.join(' · ')),
                });

                const nameRow = new Adw.EntryRow({
                    title: 'Display name',
                    text: plan.display_name || '',
                });
                expander.add_row(nameRow);

                const optionWidgets = [];
                for (const opt of (spec?.options || [])) {
                    let row;
                    if (opt.secret) {
                        const isSaved = (plan.secret_options || []).includes(opt.key);
                        row = new Adw.PasswordEntryRow({
                            title: isSaved
                                ? `${opt.label} (saved — leave blank to keep)`
                                : opt.label,
                        });
                    } else {
                        const current = plan.options && plan.options[opt.key] !== undefined
                            ? String(plan.options[opt.key])
                            : '';
                        row = new Adw.EntryRow({
                            title: opt.label,
                            text: current,
                        });
                    }
                    expander.add_row(row);
                    optionWidgets.push({opt, row});

                    if (opt.secret && (plan.secret_options || []).includes(opt.key)) {
                        const clearKeyRow = new Adw.ActionRow({
                            title: `Clear saved ${opt.label}`,
                        });
                        const clearBtn = new Gtk.Button({
                            label: 'Clear',
                            valign: Gtk.Align.CENTER,
                        });
                        clearBtn.add_css_class('destructive-action');
                        clearBtn.connect('clicked', () => {
                            runMutation(
                                ['plans', 'update', plan.id, '--stdin-json'],
                                {unset: [opt.key]},
                                `Cleared ${opt.key} for ${plan.display_name}`);
                        });
                        clearKeyRow.add_suffix(clearBtn);
                        expander.add_row(clearKeyRow);
                    }
                }

                const actionsRow = new Adw.ActionRow();
                const buttonBox = new Gtk.Box({
                    orientation: Gtk.Orientation.HORIZONTAL,
                    spacing: 8,
                    valign: Gtk.Align.CENTER,
                });

                const saveBtn = new Gtk.Button({label: 'Save'});
                saveBtn.add_css_class('suggested-action');
                saveBtn.connect('clicked', () => {
                    const options = {};
                    const unset = [];
                    for (const {opt, row} of optionWidgets) {
                        const val = row.get_text().trim();
                        if (opt.secret) {
                            if (val !== '')
                                options[opt.key] = val;
                        } else if (val !== '') {
                            options[opt.key] = val;
                        } else if (plan.options && plan.options[opt.key] !== undefined) {
                            unset.push(opt.key);
                        }
                    }
                    const payload = {
                        display_name: nameRow.get_text().trim() || plan.display_name,
                        options,
                        unset,
                    };
                    runMutation(
                        ['plans', 'update', plan.id, '--stdin-json'],
                        payload,
                        `Updated ${plan.id}`);
                });

                const removeBtn = new Gtk.Button({label: 'Remove'});
                removeBtn.add_css_class('destructive-action');
                removeBtn.connect('clicked', () => {
                    runMutation(
                        ['plans', 'remove', plan.id],
                        null,
                        `Removed ${plan.display_name || plan.id}`);
                });

                buttonBox.append(saveBtn);
                buttonBox.append(removeBtn);
                actionsRow.add_suffix(buttonBox);
                expander.add_row(actionsRow);

                activeGroup.add(expander);
                activeRows.push(expander);
            }
        };

        const buildAddGroup = data => {
            clearRows(addGroup, addRows);

            const providers = data.providers || [];
            const catalog = data.catalog || [];
            const activeTypes = new Set(providers.map(p => p.type || p.id));

            for (const spec of catalog) {
                if (spec.type === 'mock' || activeTypes.has(spec.type))
                    continue;
                const row = new Adw.ActionRow({
                    title: escapeMarkup(spec.display_name),
                    subtitle: escapeMarkup(spec.description || ''),
                });
                const addBtn = new Gtk.Button({
                    label: 'Add',
                    valign: Gtk.Align.CENTER,
                });
                addBtn.add_css_class('suggested-action');
                addBtn.connect('clicked', () => {
                    runMutation(
                        ['plans', 'add', spec.type],
                        null,
                        `Added ${spec.display_name}`);
                });
                row.add_suffix(addBtn);
                row.set_activatable_widget(addBtn);
                addGroup.add(row);
                addRows.push(row);
            }

            if (catalog.length === 0)
                return;

            const customExpander = new Adw.ExpanderRow({
                title: 'Add custom or additional plan',
                subtitle: 'Configure a custom ID, provider options, or a mock test plan',
            });

            const typeLabels = new Gtk.StringList();
            for (const spec of catalog)
                typeLabels.append(`${spec.display_name} (${spec.type})`);

            const typeCombo = new Adw.ComboRow({
                title: 'Provider type',
                model: typeLabels,
                selected: 0,
            });
            customExpander.add_row(typeCombo);

            const idRow = new Adw.EntryRow({title: 'Plan ID (optional)'});
            const nameRow = new Adw.EntryRow({title: 'Display name (optional)'});
            customExpander.add_row(idRow);
            customExpander.add_row(nameRow);

            let dynamicRows = [];
            let optionInputs = [];

            const submitRow = new Adw.ActionRow();
            const submitBtn = new Gtk.Button({
                label: 'Add plan',
                valign: Gtk.Align.CENTER,
            });
            submitBtn.add_css_class('suggested-action');
            submitRow.add_suffix(submitBtn);

            const rebuildDynamicOptions = () => {
                for (const r of dynamicRows)
                    customExpander.remove(r);
                dynamicRows = [];
                optionInputs = [];

                const spec = catalog[typeCombo.get_selected()] || catalog[0];
                for (const opt of (spec.options || [])) {
                    const row = opt.secret
                        ? new Adw.PasswordEntryRow({title: `${opt.label} (optional)`})
                        : new Adw.EntryRow({title: `${opt.label} (optional)`});
                    customExpander.add_row(row);
                    dynamicRows.push(row);
                    optionInputs.push({opt, row});
                }
                customExpander.add_row(submitRow);
                dynamicRows.push(submitRow);
            };

            submitBtn.connect('clicked', () => {
                const spec = catalog[typeCombo.get_selected()] || catalog[0];
                const options = {};
                for (const {opt, row} of optionInputs) {
                    const val = row.get_text().trim();
                    if (val !== '')
                        options[opt.key] = val;
                }
                const payload = {options};
                const pid = idRow.get_text().trim();
                const pname = nameRow.get_text().trim();
                if (pid !== '')
                    payload.id = pid;
                if (pname !== '')
                    payload.display_name = pname;

                runMutation(
                    ['plans', 'add', spec.type, '--stdin-json'],
                    payload,
                    `Added ${pname || pid || spec.display_name}`);
            });

            typeCombo.connect('notify::selected', rebuildDynamicOptions);
            rebuildDynamicOptions();

            addGroup.add(customExpander);
            addRows.push(customExpander);
        };

        const buildRefreshGroup = data => {
            clearRows(refreshGroup, refreshRows);

            const current = Math.max(30, Number(data.refresh_seconds) || 300);
            const spinRow = new Adw.SpinRow({
                title: 'Refresh interval (seconds)',
                subtitle: 'Minimum 30 seconds; picked up live by the backend service.',
                adjustment: new Gtk.Adjustment({
                    lower: 30,
                    upper: 86400,
                    step_increment: 30,
                    page_increment: 300,
                    value: current,
                }),
            });
            const applyBtn = new Gtk.Button({
                label: 'Apply',
                valign: Gtk.Align.CENTER,
            });
            applyBtn.connect('clicked', () => {
                const secs = Math.round(spinRow.get_value());
                runMutation(
                    ['plans', 'set-refresh', String(secs)],
                    null,
                    `Refresh interval set to ${secs}s`);
            });
            spinRow.add_suffix(applyBtn);
            refreshGroup.add(spinRow);
            refreshRows.push(spinRow);

            const refreshNowRow = new Adw.ActionRow({
                title: 'Refresh usage now',
                subtitle: 'Fetch all active plans immediately.',
            });
            const refreshBtn = new Gtk.Button({
                label: 'Refresh',
                valign: Gtk.Align.CENTER,
            });
            refreshBtn.connect('clicked', () => {
                runMutation(['--once'], null, 'Usage refreshed');
            });
            refreshNowRow.add_suffix(refreshBtn);
            refreshNowRow.set_activatable_widget(refreshBtn);
            refreshGroup.add(refreshNowRow);
            refreshRows.push(refreshNowRow);
        };

        const reload = async () => {
            const res = await runBackend(['plans', 'list', '--json']);
            if (!res.ok) {
                clearRows(activeGroup, activeRows);
                const errRow = new Adw.ActionRow({
                    title: 'Could not reach ai-usage-indicator CLI',
                    subtitle: escapeMarkup(res.stderr || 'Ensure the backend is installed.'),
                });
                activeGroup.add(errRow);
                activeRows.push(errRow);
                return;
            }
            let data;
            try {
                data = JSON.parse(res.stdout);
            } catch (e) {
                toast(`Invalid response from backend: ${e}`);
                return;
            }
            buildActiveGroup(data);
            buildAddGroup(data);
            buildRefreshGroup(data);
        };

        reload();
    }
}
