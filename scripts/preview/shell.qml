// Renders Global Workspaces on a made-up desktop for the README and
// marketplace images. The widget is the plugin's own, loaded as Omarchy's
// shell loads it. scripts/render-preview.py serves it a fictional desk: a
// fake Hyprland IPC with three displays and their workspaces on a private
// socket, and stand-ins for the commands it runs, so nothing about this
// computer reaches the images. A full-screen layer holds two made-up
// screens side by side, an external display and a laptop, each with its own
// wallpaper and its own stand-in for the Omarchy bar, and in each bar its
// own instance of the widget where the stock workspaces sit, as Omarchy puts
// a bar on every monitor.
//
// GLOBAL_PREVIEW_SHOTS lists the shots:
//   screens   each screen, grabbed on its own
//   bar       the external screen's widget alone
import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "plugin" as Plugin

ShellRoot {
  id: shell

  readonly property string outDir: Quickshell.env("GLOBAL_PREVIEW_OUT")
  // "<width>x<height>:<wallpaper>" per screen, in device pixels.
  readonly property var screenSpecs: String(Quickshell.env("GLOBAL_PREVIEW_SCREENS") || "").split(",").filter(function(s) { return s })
  readonly property real deviceScale: Number(Quickshell.env("GLOBAL_PREVIEW_SCALE") || "1")
  readonly property string screenName: Quickshell.env("GLOBAL_PREVIEW_SCREEN") || ""
  readonly property int expected: Number(Quickshell.env("GLOBAL_PREVIEW_EXPECTED") || "1")
  readonly property var shots: String(Quickshell.env("GLOBAL_PREVIEW_SHOTS") || "desktop").split(",")
  readonly property var targetScreen: {
    var screens = Quickshell.screens
    for (var i = 0; i < screens.length; i++) if (screens[i].name === shell.screenName) return screens[i]
    return screens.length ? screens[0] : null
  }

  // ---- Stand-in for the bar the widget sits in.
  QtObject {
    id: fakeBar
    property string position: "top"
    property bool vertical: false
    property int barSize: Style.bar.sizeHorizontal
    property var activePopout: null
    property var clickTargets: []
    property color barForeground: Commons.Color.foreground
    property color foreground: Commons.Color.foreground
    property color background: Commons.Color.background
    property color urgent: Commons.Color.urgent
    property bool foregroundAnimationEnabled: false
    property bool transparent: false
    property string fontFamily: Style.font.family
    property var shell: QtObject {
      property var barConfig: null
      property var pluginRegistry: null
      function serviceFor(id) { return null }
      function updateEntryInline(id, entry) { return true }
    }
    function run(command) {}
    function moduleWidgets(id) { return shell.widgets() }
    function requestPopout(key) { activePopout = key }
    function releasePopout(key) { if (activePopout === key) activePopout = null }
    function targetBelongsToWindow(target, window) { return false }
    function switchPanelFrom(item, direction) { return false }
    function setCenterHoverRevealSuppressed(value) {}
    function registerClickTarget(item) {}
    function unregisterClickTarget(item) {}
    function showTooltip(item, text) {}
    function hideTooltip(item) {}
  }

  // A glyph in the bar, drawn the way Omarchy's status icons are.
  component BarGlyph: Text {
    width: Style.bar.iconSlot
    height: fakeBar.barSize
    horizontalAlignment: Text.AlignHCenter
    verticalAlignment: Text.AlignVCenter
    color: Commons.Color.foreground
    font.family: Style.font.family
    font.pixelSize: Style.bar.iconFont
  }

  // One made-up screen: its wallpaper under a bar laid out like Omarchy's
  // default one, with the widget in the workspaces' place.
  component FakeScreen: Item {
    id: fake
    property string wallpaper: ""
    readonly property alias widget: screenWidget
    clip: true

    Image {
      anchors.fill: parent
      source: fake.wallpaper ? "file://" + fake.wallpaper : ""
      fillMode: Image.PreserveAspectCrop
      asynchronous: false
      smooth: true
      mipmap: true
    }

    Rectangle {
      anchors { top: parent.top; left: parent.left; right: parent.right }
      height: fakeBar.barSize
      color: Commons.Color.background

      Row {
        anchors { left: parent.left; leftMargin: Style.space(4); top: parent.top; bottom: parent.bottom }
        BarGlyph { text: "\ue900"; font.family: "omarchy" }
        Plugin.Workspaces {
          id: screenWidget
          height: parent.height
          bar: fakeBar
          settings: ({})
        }
      }

      Row {
        anchors { right: parent.right; rightMargin: Style.space(4); top: parent.top; bottom: parent.bottom }
        BarGlyph { text: "󰂯" }
        BarGlyph { text: "󰕾" }
        BarGlyph { text: "󰈀" }
      }
    }
  }

  // The screens, side by side in one layer that never takes the keyboard.
  PanelWindow {
    id: desktop
    screen: shell.targetScreen
    anchors { top: true; left: true; right: true; bottom: true }
    exclusionMode: ExclusionMode.Ignore
    color: Commons.Color.background
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "global-workspaces-preview"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

    Row {
      spacing: 20
      Repeater {
        id: screens
        model: shell.screenSpecs
        FakeScreen {
          required property string modelData
          readonly property var size: modelData.split(":")[0].split("x")
          width: Number(size[0]) / shell.deviceScale
          height: Number(size[1]) / shell.deviceScale
          wallpaper: modelData.slice(modelData.indexOf(":") + 1)
        }
      }
    }
  }

  function widgets() {
    var result = []
    for (var i = 0; i < screens.count; i++) if (screens.itemAt(i)) result.push(screens.itemAt(i).widget)
    return result
  }

  // Grabs come out at the window's device scale, so as sharp as the screen.
  function grab(item, name, next) {
    item.grabToImage(function(result) {
      result.saveToFile(shell.outDir + "/" + name + ".png")
      next()
    })
  }

  // Ready once the rules and the workspaces have arrived and the focused
  // workspace shows its layout.
  function ready() {
    var all = shell.widgets()
    if (all.length !== screens.count || Hyprland.focusedWorkspace === null) return false
    return all.every(function(widget) {
      return widget.workspaceIds().length === shell.expected
        && widget.modeCache[Hyprland.focusedWorkspace.id] !== undefined
    })
  }

  property int shot: -1
  property int waits: 0
  function nextShot() {
    shot++
    waits = 0
    if (shot >= shots.length) { Qt.quit(); return }
    settle.start()
  }
  function capture() {
    var kind = shots[shot]
    if (++waits > 30) { console.log("GLOBAL-PREVIEW-TIMEOUT " + kind); Qt.quit(); return }
    if (!shell.ready()) { settle.start(); return }
    if (kind === "bar") { shell.grab(shell.widgets()[0], "bar", shell.nextShot); return }
    // Each screen on its own, one after another.
    var grabScreen = function(index) {
      if (index >= screens.count) { shell.nextShot(); return }
      shell.grab(screens.itemAt(index), "screen-" + index, function() { grabScreen(index + 1) })
    }
    grabScreen(0)
  }

  Timer { id: settle; interval: 700; onTriggered: shell.capture() }
  Timer { interval: 1500; running: true; onTriggered: shell.nextShot() }
}
