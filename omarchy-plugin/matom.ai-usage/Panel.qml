import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui

// AI Usage — Omarchy shell front end for the ai-usage-indicator backend.
//
// Reads state.json (usage rows) and plans.json (secret-redacted config + catalog)
// written by the Python service, renders each provider inline as [icon][meter][percent],
// and provides an inline Manage Plans view that invokes `ai-usage-indicator plans ...`
// to add/remove plans in config.toml. Colors come from the active Omarchy theme.
Panel {
  id: root
  moduleName: "matom.ai-usage"
  ipcTarget: "matom.ai-usage"
  manageIpc: false

  readonly property string home: Quickshell.env("HOME")
  readonly property string cacheHome: {
    var xdg = Quickshell.env("XDG_CACHE_HOME")
    return xdg && xdg !== "" ? xdg : home + "/.cache"
  }
  readonly property string statePath: {
    var custom = String(setting("statePath", ""))
    if (custom === "") return cacheHome + "/ai-usage-indicator/state.json"
    return custom.indexOf("~/") === 0 ? home + custom.slice(1) : custom
  }
  readonly property string plansPath: {
    var idx = statePath.lastIndexOf("/")
    return (idx >= 0 ? statePath.slice(0, idx) : cacheHome + "/ai-usage-indicator") + "/plans.json"
  }
  readonly property string cliBin: {
    var custom = String(setting("cliCommand", ""))
    if (custom === "") return home + "/.local/bin/ai-usage-indicator"
    return custom.indexOf("~/") === 0 ? home + custom.slice(1) : custom
  }
  readonly property string refreshCommand: {
    var custom = String(setting("refreshCommand", ""))
    return custom !== "" ? custom : Util.shellQuote(cliBin) + " --once"
  }
  readonly property bool showMeters: setting("showMeters", true) === true
  readonly property bool brandColors: setting("brandColors", false) === true
  readonly property int staleAfterSec: Number(setting("staleAfterSec", 900)) || 900
  readonly property var hiddenPlanIds: {
    var raw = String(setting("hiddenPlans", ""))
    var parts = raw.split(",")
    var out = []
    for (var i = 0; i < parts.length; i++) {
      var trimmed = parts[i].trim()
      if (trimmed !== "") out.push(trimmed)
    }
    return out
  }

  // Fallback catalog used before plans.json exists on disk.
  readonly property var defaultCatalog: [
    {
      type: "claude",
      default_id: "claude",
      display_name: "Claude",
      description: "Claude Code plan usage (5h + weekly)",
      options: [
        { key: "credentials_path", label: "Credentials file", type: "path", secret: false, placeholder: "~/.claude/.credentials.json" }
      ]
    },
    {
      type: "codex",
      default_id: "codex",
      display_name: "Codex",
      description: "Codex CLI / ChatGPT plan usage",
      options: [
        { key: "command", label: "CLI command", type: "string", secret: false, placeholder: "codex" },
        { key: "codex_home", label: "Codex home directory", type: "path", secret: false, placeholder: "~/.codex" }
      ]
    },
    {
      type: "grok",
      default_id: "grok",
      display_name: "Grok",
      description: "Grok / SuperGrok / xAI Team usage",
      options: [
        { key: "management_key", label: "xAI Management API key (Team)", type: "string", secret: true, placeholder: "xai-..." },
        { key: "team_id", label: "Team ID", type: "string", secret: false, placeholder: "Auto-detected from auth.json" },
        { key: "allowance_usd", label: "Local fallback allowance (USD)", type: "number", secret: false, placeholder: "150" },
        { key: "auth_path", label: "Auth file", type: "path", secret: false, placeholder: "~/.grok/auth.json" }
      ]
    },
    {
      type: "antigravity",
      default_id: "antigravity",
      display_name: "Antigravity",
      description: "Google Antigravity CLI quota (Gemini + Claude)",
      options: [
        { key: "command", label: "CLI command", type: "string", secret: false, placeholder: "agy" },
        { key: "project", label: "Project ID", type: "string", secret: false, placeholder: "Optional" }
      ]
    },
    {
      type: "mock",
      default_id: "mock",
      display_name: "Mock",
      description: "Static test plan (no credentials)",
      options: [
        { key: "used", label: "Used", type: "number", secret: false, placeholder: "42" },
        { key: "limit", label: "Limit", type: "number", secret: false, placeholder: "100" },
        { key: "reset_in_hours", label: "Reset in hours", type: "number", secret: false, placeholder: "4" }
      ]
    }
  ]

  // Bar chips follow the bar's own foreground; the panel follows the popup's.
  readonly property color chipForeground: root.barForeground
  readonly property color foreground: bar ? bar.foreground : Color.foreground
  readonly property color urgent: bar ? bar.urgent : Color.urgent
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property color track: Style.selectedFillFor(foreground, Color.accent)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property bool vertical: bar ? bar.vertical : false

  // Not `state`: that name is Item's own state-machine property.
  property var usageState: null
  property var plansData: null
  property bool refreshing: false
  property bool mutating: false
  property bool manageMode: false
  property bool showCustomForm: false
  property string customType: "claude"
  property string customId: ""
  property string customName: ""
  property var customOptions: ({})
  property string formError: ""
  property bool editingInput: false
  property double nowSec: Date.now() / 1000

  readonly property var allProviders: usageState && usageState.providers ? usageState.providers : []
  readonly property var providers: {
    var out = []
    for (var i = 0; i < allProviders.length; i++) {
      if (!root.isHiddenPlan(allProviders[i].id)) out.push(allProviders[i])
    }
    return out
  }
  readonly property double updatedAt: usageState && usageState.updated_at ? Number(usageState.updated_at) : 0
  readonly property bool hasState: usageState !== null && updatedAt > 0
  readonly property bool stale: updatedAt > 0 && nowSec - updatedAt > staleAfterSec
  readonly property bool alarming: {
    for (var i = 0; i < providers.length; i++)
      if (providers[i].pressure === "near-limit") return true
    return false
  }

  readonly property var catalog: plansData && plansData.catalog && plansData.catalog.length > 0
    ? plansData.catalog : defaultCatalog
  readonly property int refreshSeconds: plansData && plansData.refresh_seconds
    ? Number(plansData.refresh_seconds) : 300
  readonly property var configuredPlans: {
    if (plansData && plansData.providers) return plansData.providers
    var fallback = []
    for (var i = 0; i < allProviders.length; i++) {
      fallback.push({
        id: allProviders[i].id,
        type: allProviders[i].id,
        display_name: allProviders[i].display_name,
        options: {},
        has_management_key: false
      })
    }
    return fallback
  }
  readonly property var quickAddPlans: {
    var activeTypes = {}
    for (var i = 0; i < configuredPlans.length; i++) {
      activeTypes[String(configuredPlans[i].type || configuredPlans[i].id)] = true
    }
    var out = []
    for (var j = 0; j < catalog.length; j++) {
      var item = catalog[j]
      if (item.type === "mock") continue
      if (!activeTypes[item.type]) out.push(item)
    }
    return out
  }
  readonly property var selectedCatalogEntry: {
    for (var i = 0; i < catalog.length; i++) {
      if (catalog[i].type === customType) return catalog[i]
    }
    return catalog.length > 0 ? catalog[0] : null
  }
  readonly property var selectedNonSecretOptions: {
    var entry = selectedCatalogEntry
    if (!entry || !entry.options) return []
    var out = []
    for (var i = 0; i < entry.options.length; i++) {
      if (!entry.options[i].secret) out.push(entry.options[i])
    }
    return out
  }

  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)) }
  function alpha(c, a) { return Qt.rgba(c.r, c.g, c.b, a) }
  function hexColor(c) {
    function channel(v) { return ("0" + Math.round(root.clamp(v, 0, 1) * 255).toString(16)).slice(-2) }
    return "#" + channel(c.r) + channel(c.g) + channel(c.b)
  }

  function isHiddenPlan(planId) {
    var target = String(planId || "")
    for (var i = 0; i < hiddenPlanIds.length; i++) {
      if (hiddenPlanIds[i] === target) return true
    }
    return false
  }

  function providerTypeFor(planId) {
    var target = String(planId || "")
    for (var i = 0; i < configuredPlans.length; i++) {
      if (String(configuredPlans[i].id) === target)
        return String(configuredPlans[i].type || "")
    }
    return ""
  }

  function hasPercent(p) {
    return !!p && p.percent !== null && p.percent !== undefined && isFinite(Number(p.percent))
  }

  // Theme-derived pressure ramp: plain foreground while there's room, a
  // half-step toward urgent at the warning line, full urgent near the limit.
  function pressureColor(p, base) {
    if (!p || p.error) return root.urgent
    if (p.pressure === "near-limit") return root.urgent
    if (p.pressure === "warning") return Qt.tint(base, root.alpha(root.urgent, 0.55))
    if (p.pressure === "unknown") return Qt.darker(base, 1.55)
    return base
  }

  // Percent when the plan API reports one; otherwise the first piece of the
  // compact label (e.g. "$0.44" for Grok's local spend). Mirrors the GNOME chip.
  function glanceText(p) {
    if (!p) return ""
    if (p.error) return "!"
    if (hasPercent(p)) return Math.round(Number(p.percent)) + "%"
    var compact = String(p.label || "").split("\n")[0].split(" · ")[0].trim()
    return compact !== "" ? compact : "—"
  }

  function agoText() {
    if (!(updatedAt > 0)) return "Never updated"
    var secs = Math.max(0, Math.round(nowSec - updatedAt))
    if (secs < 60) return "Updated " + secs + "s ago"
    if (secs < 3600) return "Updated " + Math.round(secs / 60) + "m ago"
    if (secs < 86400) return "Updated " + Math.round(secs / 3600) + "h ago"
    return "Updated " + Math.round(secs / 86400) + "d ago"
  }

  function formatRefreshInterval(secs) {
    if (secs < 60) return secs + "s"
    if (secs % 3600 === 0) return (secs / 3600) + "h"
    if (secs % 60 === 0) return (secs / 60) + "m"
    return secs + "s"
  }

  function tooltipText() {
    if (!hasState) return "AI usage — backend not running"
    if (providers.length === 0) {
      return allProviders.length > 0
        ? "AI usage — all plans hidden in widget settings"
        : "AI usage — no plans configured (click to add)"
    }
    var parts = []
    for (var i = 0; i < providers.length; i++)
      parts.push(providers[i].display_name + " " + glanceText(providers[i]))
    return parts.join(" · ") + (stale ? "  (stale)" : "")
  }

  function readState() {
    try {
      var text = stateFile.text()
      usageState = text && text.trim() !== "" ? JSON.parse(text) : null
    } catch (e) {
      // A half-read file during a write is the likely cause; the backend
      // writes atomically, so the next change or poll will land a good copy.
    }
  }

  function readPlans() {
    try {
      var text = plansFile.text()
      plansData = text && text.trim() !== "" ? JSON.parse(text) : null
    } catch (e) {
    }
  }

  function runCli(args) {
    if (!root.bar) return
    var quoted = [Util.shellQuote(root.cliBin)]
    for (var i = 0; i < args.length; i++)
      quoted.push(Util.shellQuote(String(args[i])))
    root.bar.run(quoted.join(" "))
  }

  function refreshNow() {
    if (!root.bar) return
    root.refreshing = true
    refreshTimeout.restart()
    root.bar.run(root.refreshCommand)
  }

  function openManageMode() {
    root.manageMode = true
    root.formError = ""
    plansFile.reload()
    if (!root.plansData) root.runCli(["plans", "sync"])
    panelFlick.contentY = 0
  }

  function closeManageMode() {
    root.manageMode = false
    root.showCustomForm = false
    root.formError = ""
    root.editingInput = false
    panelFlick.contentY = 0
    Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  function addBuiltInPlan(providerType) {
    root.formError = ""
    root.mutating = true
    mutateTimeout.restart()
    root.runCli(["plans", "add", providerType])
  }

  function removePlan(planId) {
    root.formError = ""
    root.mutating = true
    mutateTimeout.restart()
    root.runCli(["plans", "remove", planId])
  }

  function setRefreshInterval(seconds) {
    root.formError = ""
    root.mutating = true
    mutateTimeout.restart()
    root.runCli(["plans", "set-refresh", String(seconds)])
  }

  function selectCustomType(providerType) {
    root.customType = providerType
    root.customOptions = ({})
    root.formError = ""
  }

  function setCustomOption(key, val) {
    var next = {}
    for (var k in root.customOptions) next[k] = root.customOptions[k]
    next[key] = val
    root.customOptions = next
  }

  function submitCustomPlan() {
    var idVal = root.customId.trim()
    if (idVal !== "" && (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(idVal) || idVal.indexOf("..") !== -1)) {
      root.formError = "Plan ID may only use letters, digits, '.', '_' or '-'."
      return
    }
    if (idVal !== "") {
      for (var i = 0; i < configuredPlans.length; i++) {
        if (String(configuredPlans[i].id) === idVal) {
          root.formError = "A plan with ID '" + idVal + "' already exists."
          return
        }
      }
    }

    var args = ["plans", "add", root.customType]
    if (idVal !== "") {
      args.push("--id")
      args.push(idVal)
    }
    var nameVal = root.customName.trim()
    if (nameVal !== "") {
      args.push("--name")
      args.push(nameVal)
    }
    var opts = root.selectedNonSecretOptions
    for (var j = 0; j < opts.length; j++) {
      var opt = opts[j]
      var raw = String(root.customOptions[opt.key] || "").trim()
      if (raw === "") continue
      if (opt.type === "number" && (!isFinite(Number(raw)) || Number(raw) < 0)) {
        root.formError = opt.label + " must be a non-negative number."
        return
      }
      args.push("--option")
      args.push(opt.key + "=" + raw)
    }

    root.formError = ""
    root.mutating = true
    mutateTimeout.restart()
    root.runCli(args)
    root.customId = ""
    root.customName = ""
    root.customOptions = ({})
    root.showCustomForm = false
  }

  function planSubtitle(plan) {
    var parts = [String(plan.id || "")]
    if (plan.type && plan.type !== plan.id) parts.push(String(plan.type))
    if (plan.has_management_key) parts.push("team key")
    if (root.isHiddenPlan(plan.id)) parts.push("hidden")
    return parts.join(" · ")
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onOpenedChanged: {
    if (opened) {
      nowSec = Date.now() / 1000
      stateFile.reload()
      plansFile.reload()
      Qt.callLater(function() { keyCatcher.forceActiveFocus() })
    } else {
      manageMode = false
      showCustomForm = false
      formError = ""
      editingInput = false
    }
  }

  FileView {
    id: stateFile
    path: root.statePath
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: {
      root.readState()
      root.refreshing = false
      root.mutating = false
    }
    onLoadFailed: root.usageState = null
  }

  FileView {
    id: plansFile
    path: root.plansPath
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: {
      root.readPlans()
      root.mutating = false
    }
    onLoadFailed: root.plansData = null
  }

  // Fallback poll (an atomic rename can slip past a watch) and the clock for
  // the "updated ago" line and stale dimming.
  Timer {
    interval: 15000
    running: true
    repeat: true
    onTriggered: {
      root.nowSec = Date.now() / 1000
      stateFile.reload()
      plansFile.reload()
    }
  }

  Timer {
    id: refreshTimeout
    interval: 90000
    onTriggered: root.refreshing = false
  }

  Timer {
    id: mutateTimeout
    interval: 20000
    onTriggered: {
      root.mutating = false
      stateFile.reload()
      plansFile.reload()
    }
  }

  IpcHandler {
    target: root.ipcTarget
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function manage(): void { root.open(); root.openManageMode() }
    function refresh(): string { root.refreshNow(); return "ok" }
  }

  // ---------------------------------------------------------------- bar

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    labelVisible: false
    hasVisualContent: true
    dimmed: root.stale
    tooltipText: root.tooltipText()
    fixedWidth: root.vertical ? -1 : chips.implicitWidth + scaledHorizontalMargin * 2
    fixedHeight: root.vertical ? chips.implicitHeight + scaledVerticalPadding * 2 : -1

    onPressed: function(buttonCode) {
      if (buttonCode === Qt.MiddleButton || buttonCode === Qt.RightButton) root.refreshNow()
      else root.toggle()
    }

    Grid {
      id: chips
      anchors.centerIn: parent
      columns: root.vertical ? 1 : Math.max(1, root.providers.length)
      columnSpacing: Style.space(10)
      rowSpacing: Style.space(6)

      // No visible providers yet: a single placeholder, so the widget stays clickable.
      Text {
        visible: root.providers.length === 0
        textFormat: Text.PlainText
        text: root.hasState ? (root.vertical ? "+AI" : "AI +") : (root.vertical ? "AI" : "AI …")
        color: root.alpha(root.chipForeground, 0.6)
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
        font.bold: true
      }

      Repeater {
        model: root.providers

        Chip {
          required property var modelData
          provider: modelData
        }
      }
    }
  }

  // [icon][meter][percent] horizontally; icon over percent on a vertical bar.
  component Chip: Grid {
    id: chip
    property var provider: null
    readonly property color tone: root.pressureColor(provider, root.chipForeground)

    columns: root.vertical ? 1 : 3
    spacing: Style.space(root.vertical ? 2 : 5)
    horizontalItemAlignment: Grid.AlignHCenter
    verticalItemAlignment: Grid.AlignVCenter

    ProviderIcon {
      providerId: chip.provider ? chip.provider.id : ""
      providerType: chip.provider ? root.providerTypeFor(chip.provider.id) : ""
      name: chip.provider ? chip.provider.display_name : ""
      size: Style.bar.iconCanvas - 2
      tint: root.chipForeground
    }

    Meter {
      visible: root.showMeters && !root.vertical
      width: Style.space(34)
      thickness: Style.space(5)
      value: root.hasPercent(chip.provider) ? Number(chip.provider.percent) / 100 : -1
      fill: chip.tone
      trackColor: root.alpha(root.chipForeground, 0.18)
    }

    Text {
      textFormat: Text.PlainText
      text: root.glanceText(chip.provider)
      color: chip.provider && (chip.provider.error || chip.provider.pressure !== "normal")
        ? chip.tone : root.chipForeground
      font.family: root.fontFamily
      font.pixelSize: root.vertical ? Style.font.caption : Style.font.body
      font.features: { "tnum": 1 }
    }
  }

  // ---------------------------------------------------------------- panel

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(356))
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(600))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent

      onMoveRequested: function(dx, dy) {
        if (root.editingInput) return
        if (dy !== 0)
          panelFlick.contentY = root.clamp(panelFlick.contentY + dy * Style.space(56), 0,
                                           Math.max(0, panelFlick.contentHeight - panelFlick.height))
      }
      onActivateRequested: {
        if (root.editingInput) return
        if (!root.manageMode) root.refreshNow()
      }
      onCloseRequested: {
        if (root.manageMode) root.closeManageMode()
        else root.close()
      }
      onTabRequested: function(direction) {
        if (!root.editingInput) root.switchPanel(direction)
      }
      onTextKey: function(t) {
        if (root.editingInput) return
        if ((t === "r" || t === "R") && !root.manageMode) root.refreshNow()
        else if (t === "m" || t === "M") {
          if (root.manageMode) root.closeManageMode()
          else root.openManageMode()
        }
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: column
          width: panelFlick.width
          spacing: Style.space(12)

          // ==================== MAIN USAGE VIEW ====================

          Column {
            visible: !root.manageMode
            width: parent.width
            spacing: Style.space(12)

            PanelHero {
              width: parent.width
              title: "AI Usage"
              meta: root.refreshing ? "Refreshing…" : root.agoText()
              foreground: root.foreground
              fontFamily: root.fontFamily
              iconComponent: Component {
                Text {
                  textFormat: Text.PlainText
                  text: "󱚣"
                  color: root.alarming ? root.urgent : root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.display
                }
              }
            }

            Text {
              visible: !root.hasState && root.providers.length === 0
              width: parent.width
              topPadding: Style.space(8)
              textFormat: Text.PlainText
              text: "No usage data yet.\nStart the backend with\nsystemctl --user start ai-usage-indicator"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              horizontalAlignment: Text.AlignHCenter
              wrapMode: Text.WordWrap
            }

            Text {
              visible: root.hasState && root.providers.length === 0
              width: parent.width
              topPadding: Style.space(8)
              textFormat: Text.PlainText
              text: root.allProviders.length > 0
                ? "All active plans are hidden by widget settings (hiddenPlans)."
                : "No AI plans configured.\nOpen Manage plans to add Claude, Codex, Grok, or Antigravity."
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              horizontalAlignment: Text.AlignHCenter
              wrapMode: Text.WordWrap
            }

            PanelSeparator {
              visible: root.providers.length > 0
              foreground: root.foreground
            }

            PanelSectionHeader {
              visible: root.providers.length > 0
              text: "PLANS"
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Repeater {
              model: root.providers

              ProviderRow {
                required property var modelData
                width: column.width
                provider: modelData
              }
            }

            PanelSeparator { foreground: root.foreground }

            Row {
              width: parent.width
              spacing: Style.space(8)

              Button {
                width: Math.floor((parent.width - parent.spacing) / 2)
                text: root.refreshing ? "Refreshing…" : "Refresh"
                iconText: "󰑐"
                iconSpinning: root.refreshing
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                fontSize: Style.font.bodySmall
                verticalPadding: Style.spacing.controlPaddingY
                onClicked: root.refreshNow()
              }

              Button {
                width: parent.width - Math.floor((parent.width - parent.spacing) / 2) - parent.spacing
                text: "Manage plans"
                iconText: "󰒓"
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                fontSize: Style.font.bodySmall
                verticalPadding: Style.spacing.controlPaddingY
                onClicked: root.openManageMode()
              }
            }
          }

          // ==================== MANAGE PLANS VIEW ====================

          Column {
            visible: root.manageMode
            width: parent.width
            spacing: Style.space(12)

            PanelHero {
              width: parent.width
              title: "Manage Plans"
              meta: root.mutating
                ? "Updating config…"
                : root.configuredPlans.length + " active · refresh " + root.formatRefreshInterval(root.refreshSeconds)
              foreground: root.foreground
              fontFamily: root.fontFamily
              iconComponent: Component {
                Text {
                  textFormat: Text.PlainText
                  text: "󰒓"
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.display
                }
              }
            }

            Button {
              width: parent.width
              text: "Back to usage"
              iconText: "󰁍"
              bordered: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.bodySmall
              verticalPadding: Style.spacing.controlPaddingY
              onClicked: root.closeManageMode()
            }

            PanelSeparator { foreground: root.foreground }

            PanelSectionHeader {
              text: "ACTIVE PLANS"
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Text {
              visible: root.configuredPlans.length === 0
              width: parent.width
              textFormat: Text.PlainText
              text: "No active plans. Add one below."
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            Repeater {
              model: root.configuredPlans

              Item {
                id: activeRow
                required property var modelData
                width: column.width
                implicitHeight: Math.max(activeTextCol.implicitHeight, removeBtn.implicitHeight, Style.space(34))

                ProviderIcon {
                  id: activeIcon
                  anchors.left: parent.left
                  anchors.verticalCenter: parent.verticalCenter
                  providerId: activeRow.modelData.id || ""
                  providerType: activeRow.modelData.type || ""
                  name: activeRow.modelData.display_name || ""
                  size: Style.font.iconLarge
                  tint: root.foreground
                }

                Column {
                  id: activeTextCol
                  anchors.left: activeIcon.right
                  anchors.leftMargin: Style.space(8)
                  anchors.right: removeBtn.left
                  anchors.rightMargin: Style.space(8)
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(2)

                  Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    text: activeRow.modelData.display_name || activeRow.modelData.id || ""
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                    font.bold: true
                    elide: Text.ElideRight
                  }

                  Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    text: root.planSubtitle(activeRow.modelData)
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    elide: Text.ElideRight
                  }
                }

                PillButton {
                  id: removeBtn
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  label: "Remove"
                  destructive: true
                  enabled: !root.mutating
                  onClicked: root.removePlan(activeRow.modelData.id)
                }
              }
            }

            PanelSeparator { foreground: root.foreground }

            PanelSectionHeader {
              text: "ADD A PLAN"
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Text {
              visible: root.quickAddPlans.length === 0
              width: parent.width
              textFormat: Text.PlainText
              text: "All built-in plans are active. Use Custom plan below to add another account or options."
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            Repeater {
              model: root.quickAddPlans

              Item {
                id: addRow
                required property var modelData
                width: column.width
                implicitHeight: Math.max(addTextCol.implicitHeight, addBtn.implicitHeight, Style.space(34))

                ProviderIcon {
                  id: addIcon
                  anchors.left: parent.left
                  anchors.verticalCenter: parent.verticalCenter
                  providerId: addRow.modelData.default_id || addRow.modelData.type || ""
                  providerType: addRow.modelData.type || ""
                  name: addRow.modelData.display_name || ""
                  size: Style.font.iconLarge
                  tint: root.foreground
                }

                Column {
                  id: addTextCol
                  anchors.left: addIcon.right
                  anchors.leftMargin: Style.space(8)
                  anchors.right: addBtn.left
                  anchors.rightMargin: Style.space(8)
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(2)

                  Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    text: addRow.modelData.display_name || addRow.modelData.type || ""
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                    font.bold: true
                    elide: Text.ElideRight
                  }

                  Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    text: addRow.modelData.description || ""
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    elide: Text.ElideRight
                  }
                }

                PillButton {
                  id: addBtn
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  label: "+ Add"
                  enabled: !root.mutating
                  onClicked: root.addBuiltInPlan(addRow.modelData.type)
                }
              }
            }

            Button {
              width: parent.width
              text: root.showCustomForm ? "Hide custom plan form" : "Add custom plan / options…"
              iconText: root.showCustomForm ? "󰅃" : "󰐕"
              bordered: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.bodySmall
              verticalPadding: Style.spacing.controlPaddingY
              onClicked: {
                root.showCustomForm = !root.showCustomForm
                root.formError = ""
              }
            }

            Rectangle {
              visible: root.showCustomForm
              width: parent.width
              implicitHeight: customFormCol.implicitHeight + Style.space(20)
              radius: Style.space(8)
              color: root.alpha(root.foreground, 0.05)
              border.width: 1
              border.color: root.alpha(root.foreground, 0.14)

              Column {
                id: customFormCol
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: Style.space(10)
                spacing: Style.space(8)

                Text {
                  textFormat: Text.PlainText
                  text: "Provider type"
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }

                Flow {
                  width: parent.width
                  spacing: Style.space(6)

                  Repeater {
                    model: root.catalog

                    PillButton {
                      required property var modelData
                      label: modelData.display_name || modelData.type
                      active: root.customType === modelData.type
                      onClicked: root.selectCustomType(modelData.type)
                    }
                  }
                }

                FieldInput {
                  width: parent.width
                  label: "Plan ID (optional)"
                  placeholder: root.selectedCatalogEntry ? root.selectedCatalogEntry.default_id : ""
                  text: root.customId
                  onEdited: function(v) { root.customId = v }
                }

                FieldInput {
                  width: parent.width
                  label: "Display name (optional)"
                  placeholder: root.selectedCatalogEntry ? root.selectedCatalogEntry.display_name : ""
                  text: root.customName
                  onEdited: function(v) { root.customName = v }
                }

                Repeater {
                  model: root.selectedNonSecretOptions

                  FieldInput {
                    required property var modelData
                    width: customFormCol.width
                    label: modelData.label + " (optional)"
                    placeholder: modelData.placeholder || ""
                    text: root.customOptions[modelData.key] || ""
                    onEdited: function(v) { root.setCustomOption(modelData.key, v) }
                  }
                }

                Text {
                  visible: root.customType === "grok"
                  width: parent.width
                  textFormat: Text.PlainText
                  text: "Grok team management_key stays private in config.toml (0600) or $XAI_MANAGEMENT_KEY."
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                }

                Text {
                  visible: root.formError !== ""
                  width: parent.width
                  textFormat: Text.PlainText
                  text: root.formError
                  color: root.urgent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                }

                Button {
                  width: parent.width
                  text: "Add plan"
                  iconText: "󰐕"
                  bordered: true
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  fontSize: Style.font.bodySmall
                  verticalPadding: Style.spacing.controlPaddingY
                  onClicked: root.submitCustomPlan()
                }
              }
            }

            PanelSeparator { foreground: root.foreground }

            PanelSectionHeader {
              text: "REFRESH INTERVAL"
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Flow {
              width: parent.width
              spacing: Style.space(6)

              Repeater {
                model: [
                  { label: "1m", secs: 60 },
                  { label: "2m", secs: 120 },
                  { label: "5m", secs: 300 },
                  { label: "10m", secs: 600 },
                  { label: "15m", secs: 900 },
                  { label: "30m", secs: 1800 }
                ]

                PillButton {
                  required property var modelData
                  label: modelData.label
                  active: root.refreshSeconds === modelData.secs
                  enabled: !root.mutating
                  onClicked: root.setRefreshInterval(modelData.secs)
                }
              }
            }
          }
        }
      }
    }
  }

  // Name and value, meter, then the breakdown and reset time underneath.
  component ProviderRow: Column {
    id: row
    property var provider: null
    readonly property color tone: root.pressureColor(provider, root.foreground)

    spacing: Style.space(6)

    Item {
      width: parent.width
      implicitHeight: Math.max(rowIcon.height, rowName.implicitHeight, rowValue.implicitHeight)

      ProviderIcon {
        id: rowIcon
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        providerId: row.provider ? row.provider.id : ""
        providerType: row.provider ? root.providerTypeFor(row.provider.id) : ""
        name: row.provider ? row.provider.display_name : ""
        size: Style.font.iconLarge
        tint: root.foreground
      }

      Text {
        id: rowName
        textFormat: Text.PlainText
        text: row.provider ? row.provider.display_name : ""
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
        font.bold: true
        elide: Text.ElideRight
        anchors.left: rowIcon.right
        anchors.leftMargin: Style.space(8)
        anchors.right: rowValue.left
        anchors.rightMargin: Style.spacing.sm
        anchors.verticalCenter: parent.verticalCenter
      }

      Text {
        id: rowValue
        textFormat: Text.PlainText
        text: root.glanceText(row.provider)
        color: row.provider && (row.provider.error || row.provider.pressure !== "normal")
          ? row.tone : root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
        font.features: { "tnum": 1 }
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
      }
    }

    Meter {
      width: parent.width
      value: root.hasPercent(row.provider) ? Number(row.provider.percent) / 100 : -1
      fill: row.tone
      trackColor: root.track
    }

    Text {
      textFormat: Text.PlainText
      width: parent.width
      visible: text !== ""
      text: row.provider ? String(row.provider.error || row.provider.label || "") : ""
      color: row.provider && row.provider.error ? root.urgent : root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      font.features: { "tnum": 1 }
      lineHeight: 1.2
      wrapMode: Text.WordWrap
    }

    Text {
      textFormat: Text.PlainText
      width: parent.width
      visible: text !== ""
      text: row.provider && row.provider.reset_text ? String(row.provider.reset_text) : ""
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }
  }

  // Compact themed pill button for Add / Remove / selector controls.
  component PillButton: Rectangle {
    id: pill
    property string label: ""
    property bool active: false
    property bool destructive: false
    signal clicked()

    implicitWidth: pillText.implicitWidth + Style.space(18)
    implicitHeight: pillText.implicitHeight + Style.space(10)
    radius: Style.space(6)
    opacity: enabled ? 1.0 : 0.45

    readonly property color accentTone: destructive ? root.urgent : root.foreground
    color: active
      ? root.alpha(accentTone, 0.24)
      : (pillMouse.containsMouse ? root.alpha(accentTone, 0.16) : root.alpha(accentTone, 0.08))
    border.width: 1
    border.color: active
      ? root.alpha(accentTone, 0.65)
      : root.alpha(accentTone, destructive ? 0.35 : 0.22)

    Behavior on color { ColorAnimation { duration: 120 } }

    Text {
      id: pillText
      anchors.centerIn: parent
      textFormat: Text.PlainText
      text: pill.label
      color: pill.destructive ? root.urgent : root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      font.bold: pill.active
    }

    MouseArea {
      id: pillMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onClicked: pill.clicked()
    }
  }

  // Compact themed text field for custom plan options.
  component FieldInput: Column {
    id: field
    property string label: ""
    property string placeholder: ""
    property string text: ""
    signal edited(string value)

    spacing: Style.space(3)
    onTextChanged: if (inputBox.text !== text) inputBox.text = text

    Text {
      textFormat: Text.PlainText
      text: field.label
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }

    Rectangle {
      width: parent.width
      height: Style.space(28)
      radius: Style.space(5)
      color: root.alpha(root.foreground, 0.06)
      border.width: 1
      border.color: inputBox.activeFocus
        ? root.alpha(root.foreground, 0.55)
        : root.alpha(root.foreground, 0.18)

      Text {
        anchors.fill: parent
        anchors.leftMargin: Style.space(8)
        anchors.rightMargin: Style.space(8)
        verticalAlignment: Text.AlignVCenter
        visible: inputBox.text === ""
        textFormat: Text.PlainText
        text: field.placeholder
        color: root.alpha(root.foreground, 0.38)
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
      }

      TextInput {
        id: inputBox
        anchors.fill: parent
        anchors.leftMargin: Style.space(8)
        anchors.rightMargin: Style.space(8)
        verticalAlignment: TextInput.AlignVCenter
        clip: true
        color: root.foreground
        selectionColor: root.alpha(root.foreground, 0.28)
        selectedTextColor: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        Component.onCompleted: text = field.text
        onTextEdited: field.edited(text)
        onActiveFocusChanged: root.editingInput = activeFocus
      }
    }
  }

  // Rounded track filled to `value` (0–1); an unknown value leaves it empty.
  component Meter: Item {
    id: meter
    property real value: -1
    property color fill: root.foreground
    property color trackColor: root.track
    property real thickness: Math.max(Style.space(4), Math.round(Style.spacing.controlHeight * 0.14))

    implicitHeight: thickness
    height: thickness

    Rectangle {
      id: meterTrack
      anchors.fill: parent
      radius: height / 2
      color: meter.trackColor
    }

    Rectangle {
      visible: meter.value > 0
      anchors.left: meterTrack.left
      anchors.verticalCenter: meterTrack.verticalCenter
      height: meterTrack.height
      radius: meterTrack.radius
      width: Math.max(height, meterTrack.width * root.clamp(meter.value, 0, 1))
      color: meter.fill

      Behavior on width {
        NumberAnimation { duration: 160; easing.type: Easing.OutCubic }
      }
    }
  }

  // assets/<id>.svg (falling back to assets/<type>.svg for custom ids). Themed
  // (the default), the SVG's own colors are swapped for the theme foreground and
  // the result loaded as a data URL, so the mark is redrawn in the theme color
  // at full sharpness. brandColors shows the file as-is.
  component ProviderIcon: Item {
    id: icon
    property string providerId: ""
    property string providerType: ""
    property string name: ""
    property real size: Style.bar.iconCanvas
    property color tint: root.foreground
    property bool triedFallback: false

    onProviderIdChanged: triedFallback = false
    onProviderTypeChanged: triedFallback = false

    readonly property string effectiveId: (triedFallback && providerType !== "" && providerType !== providerId)
      ? providerType : providerId
    readonly property string fileUrl: effectiveId !== "" ? String(Qt.resolvedUrl("assets/" + effectiveId + ".svg")) : ""
    readonly property string svgText: svgFile.loaded ? svgFile.text() : ""
    readonly property bool ready: iconImage.status === Image.Ready

    width: size
    height: size

    FileView {
      id: svgFile
      property bool loaded: false
      path: icon.fileUrl.indexOf("file://") === 0 ? decodeURIComponent(icon.fileUrl.slice(7)) : ""
      printErrors: false
      onLoaded: loaded = true
      onLoadFailed: {
        loaded = false
        if (!icon.triedFallback && icon.providerType !== "" && icon.providerType !== icon.providerId)
          icon.triedFallback = true
      }
      onPathChanged: loaded = false
    }

    Image {
      id: iconImage
      anchors.fill: parent
      source: {
        if (root.brandColors || icon.svgText === "") return icon.fileUrl
        var svg = icon.svgText.replace(/#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b/g, root.hexColor(icon.tint))
        return "data:image/svg+xml;utf8," + encodeURIComponent(svg)
      }
      sourceSize.width: Math.ceil(icon.size * Screen.devicePixelRatio)
      sourceSize.height: Math.ceil(icon.size * Screen.devicePixelRatio)
      fillMode: Image.PreserveAspectFit
      smooth: true
      visible: icon.ready
    }

    Text {
      anchors.centerIn: parent
      visible: !icon.ready
      textFormat: Text.PlainText
      text: icon.name !== "" ? icon.name.charAt(0).toUpperCase() : "?"
      color: icon.tint
      font.family: root.fontFamily
      font.pixelSize: Math.round(icon.size * 0.8)
      font.bold: true
    }
  }
}
