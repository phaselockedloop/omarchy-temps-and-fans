import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import qs.Ui
import qs.Commons
import qs.Commons as Commons

Panel {
  id: root
  moduleName: "thermals.fans"
  ipcTarget: "thermals.fans"
  manageIpc: false

  property var snapshot: ({ ok: false })
  property bool busy: false
  property bool refreshQueued: false
  property string notice: ""
  property bool noticeError: false
  property int cpuPreview: 25
  property int casePreview: 40
  property string selectedPreset: snapshot.ok && snapshot.active_preset ? snapshot.active_preset : "silent"
  property string presetName: "Silent"
  property var editCurves: ({ cpu: [], case: [] })
  property bool editingDirty: false
  property bool curveEditorOpen: false
  readonly property var presetIds: ["default", "full", "silent", "custom"]
  property string focusSection: "cpuFan"
  property bool cursorActive: false
  readonly property color fg: root.bar ? root.bar.foreground : Commons.Color.foreground
  readonly property color urgentColor: root.bar ? root.bar.urgent : Commons.Color.urgent
  readonly property string fontFamily: root.bar ? root.bar.fontFamily : Style.font.family
  readonly property string helperPath: decodeURIComponent(Qt.resolvedUrl("thermalsctl").toString().replace("file://", ""))
  readonly property real cpuTemp: snapshot.ok && snapshot.cpu && snapshot.cpu.temp !== null && snapshot.cpu.temp !== undefined ? snapshot.cpu.temp : -1
  readonly property bool isHot: cpuTemp >= 85
  readonly property bool controllable: snapshot.ok && snapshot.backend === "direct" && snapshot.controllable === true
  readonly property bool manualMode: snapshot.ok && snapshot.fans && (snapshot.fans.cpu.mode === "manual" || snapshot.fans.case.mode === "manual")
  readonly property string activeNotice: root.notice !== "" ? root.notice : (snapshot.ok && snapshot.backend_error ? snapshot.backend_error : "")
  readonly property bool activeNoticeError: root.notice !== "" ? root.noticeError : Boolean(snapshot.ok && snapshot.backend_error)

  function c(value) { return value === null || value === undefined || value < 0 ? "--" : Math.round(value) + "°C" }
  function ghz(value) { return value ? (value / 1000).toFixed(2) + " GHz" : "--" }
  function fanInfo(role) {
    return snapshot.ok && snapshot.fans && snapshot.fans[role] ? snapshot.fans[role] : null
  }
  function fanDuty(role) {
    var info = fanInfo(role)
    return info && info.duty !== null && info.duty !== undefined ? Number(info.duty) : null
  }
  function fanRpm(role) {
    var info = fanInfo(role)
    return info && info.rpm !== null && info.rpm !== undefined ? Number(info.rpm) : null
  }
  function roleControllable(role) {
    var info = fanInfo(role)
    return root.controllable && info !== null && info.mode !== "unavailable"
  }
  function refresh() {
    if (statusProc.running) {
      refreshQueued = true
      return
    }
    statusProc.running = true
  }
  function preset(id) { return snapshot.presets && snapshot.presets[id] ? snapshot.presets[id] : ({ name: id, cpu: [], case: [] }) }
  function syncPresetEditor() {
    var selected = preset(selectedPreset)
    presetName = selected.name || selectedPreset
    editCurves = { cpu: JSON.parse(JSON.stringify(selected.cpu || [])), case: JSON.parse(JSON.stringify(selected.case || [])) }
  }
  function selectPreset(id) {
    if (!root.controllable || root.busy) return
    selectedPreset = id
    editingDirty = false
    syncPresetEditor()
    runAction(["select", id])
  }
  function stageCurvePoint(role, index, temperature, duty) {
    if (!editCurves[role] || index < 0 || index >= editCurves[role].length) return
    editCurves[role][index] = [Math.round(temperature), Math.round(duty)]
    editingDirty = true
  }
  function changeCurvePoint(role, index, temperature, duty) {
    var next = { cpu: JSON.parse(JSON.stringify(editCurves.cpu || [])), case: JSON.parse(JSON.stringify(editCurves.case || [])) }
    if (!next[role] || index < 0 || index >= next[role].length) return
    next[role][index] = [Math.round(temperature), Math.round(duty)]
    editCurves = next
    editingDirty = true
  }
  function addCurvePoint(role) {
    var next = { cpu: JSON.parse(JSON.stringify(editCurves.cpu || [])), case: JSON.parse(JSON.stringify(editCurves.case || [])) }
    var points = next[role]
    if (points.length >= 8) return
    var previous = points.length ? points[points.length - 1] : [0, 25]
    var temperature = Math.min(100, Number(previous[0]) + 5)
    if (temperature <= Number(previous[0])) return
    points.push([temperature, Number(previous[1])])
    editCurves = next
    editingDirty = true
  }
  function savePreset() {
    if (!root.controllable || root.busy) return
    runAction(["preset-save", selectedPreset, presetName, JSON.stringify(editCurves.cpu), JSON.stringify(editCurves.case)])
    editingDirty = false
  }
  function runAction(args) {
    if (actionProc.running) return
    notice = ""
    noticeError = false
    busy = true
    actionProc.command = [helperPath].concat(args)
    actionProc.running = true
  }
  function moveCursor(dy) {
    var sections = ["cpuFan", "caseFan", "restore"]
    var index = Math.max(0, sections.indexOf(focusSection))
    focusSection = sections[Math.max(0, Math.min(sections.length - 1, index + (dy > 0 ? 1 : -1)))]
  }
  function adjustCurrent(dx) {
    if (root.busy || root.isHot) return
    if (focusSection === "cpuFan" && root.roleControllable("cpu")) {
      cpuPreview = Math.max(5, Math.min(100, cpuPreview + dx * 5))
      runAction(["manual", "cpu", String(cpuPreview)])
    } else if (focusSection === "caseFan" && root.roleControllable("case")) {
      casePreview = Math.max(5, Math.min(100, casePreview + dx * 5))
      runAction(["manual", "case", String(casePreview)])
    }
  }
  function activateCurrent() {
    if (!root.controllable || root.busy) return
    if (focusSection === "restore") selectPreset(selectedPreset)
  }

  onOpenedChanged: {
    if (opened) {
      refresh()
      cursorActive = false
      focusSection = "cpuFan"
    }
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Timer {
    interval: root.opened ? 2000 : 10000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  Process {
    id: statusProc
    command: [root.helperPath, "status"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        try {
          var data = JSON.parse(String(text || "{}"))
          if (data.ok) {
            var wasDragging = cpuFanRow.dragging || caseFanRow.dragging
            root.snapshot = data
            if (!root.editingDirty) root.syncPresetEditor()
            if (!wasDragging && !root.busy) {
              var cpuDuty = root.fanDuty("cpu")
              var caseDuty = root.fanDuty("case")
              if (cpuDuty !== null) root.cpuPreview = cpuDuty
              if (caseDuty !== null) root.casePreview = caseDuty
            }
          } else {
            root.notice = data.error || "Unable to read thermal sensors"
            root.noticeError = true
          }
        } catch (error) {
          root.notice = "Telemetry update failed: " + String(error)
          root.noticeError = true
        }
      }
    }
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: if (String(text || "").trim() !== "") {
        root.notice = String(text).trim()
        root.noticeError = true
      }
    }
    onRunningChanged: if (!running && root.refreshQueued) {
      root.refreshQueued = false
      statusProc.running = true
    }
  }

  Component.onCompleted: root.refresh()

  IpcHandler {
    target: "thermals.fans"
    function toggle(): void { root.toggle() }
    function refresh(): void { root.refresh() }
    function state(): string { return JSON.stringify(root.snapshot) }
    function message(): string { return root.activeNotice }
  }

  Process {
    id: actionProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        try {
          var data = JSON.parse(String(text || "{}"))
          if (data.ok) {
            root.notice = data.message || "Fan control updated"
            root.noticeError = false
            if (data.fans) {
              if (data.fans.cpu && data.fans.cpu.duty !== null && data.fans.cpu.duty !== undefined) root.cpuPreview = Number(data.fans.cpu.duty)
              if (data.fans.case && data.fans.case.duty !== null && data.fans.case.duty !== undefined) root.casePreview = Number(data.fans.case.duty)
            }
          } else {
            root.notice = data.error || "Fan control failed"
            root.noticeError = true
          }
        } catch (error) {
          root.notice = "Fan control did not return a valid response"
          root.noticeError = true
        }
      }
    }
    onRunningChanged: if (!running) {
      root.busy = false
      root.refresh()
    }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "󰔏"
    active: root.isHot
    useActiveColor: true
    tooltipText: root.snapshot.ok
      ? "CPU " + root.c(root.snapshot.cpu.temp) + (root.fanRpm("cpu") !== null ? " · " + root.fanRpm("cpu") + " RPM" : "")
      : "Thermals & Fans"
    onPressed: function(mouseButton) { root.toggle() }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(380))
    contentHeight: panel.fittedContentHeight(panelColumn.implicitHeight, Style.space(620))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onMoveRequested: function(dx, dy) {
        if (!root.cursorActive) { root.cursorActive = true; return }
        if (dy !== 0) root.moveCursor(dy)
        else if (dx !== 0) root.adjustCurrent(dx)
      }
      onActivateRequested: if (root.cursorActive) root.activateCurrent()
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      ScrollView {
        id: scrollArea
        anchors.fill: parent
        clip: true
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        ScrollBar.vertical.policy: panelColumn.implicitHeight > height ? ScrollBar.AsNeeded : ScrollBar.AlwaysOff

        Column {
          id: panelColumn
          width: scrollArea.availableWidth
          spacing: Style.space(14)

          PanelHero {
            title: "Thermals & Fans"
            meta: root.snapshot.ok
              ? (root.snapshot.backend !== "direct"
                ? "Telemetry only · install control service"
                : (!root.controllable
                  ? "No fan controller · check hwmon driver"
                  : (root.manualMode ? "Manual · held until restored" : (root.preset(root.selectedPreset).name || "Profile") + " · " + (root.snapshot.controller || "direct hwmon"))))
              : "Reading hardware sensors"
            detail: root.c(root.cpuTemp)
            foreground: root.fg
            fontFamily: root.fontFamily
            iconComponent: Component {
              Text {
                textFormat: Text.PlainText
                text: "󰔏"
                color: root.isHot ? root.urgentColor : root.fg
                font.family: root.fontFamily
                font.pixelSize: Style.font.display
              }
            }
          }

          PanelSeparator { foreground: root.fg }

          Column {
            width: parent.width
            spacing: Style.space(7)
            PanelSectionHeader { text: "TEMPERATURES"; foreground: root.fg; fontFamily: root.fontFamily }
            StatRow { label: "CPU Tctl"; value: root.snapshot.ok ? root.c(root.snapshot.cpu.temp) : "--" }
            Repeater {
              model: root.snapshot.ok ? root.snapshot.gpus : []
              Column {
                required property var modelData
                property var gpu: modelData
                width: panelColumn.width
                spacing: Style.space(4)
                Text { textFormat: Text.PlainText; text: parent.gpu.name; color: root.fg; font.family: root.fontFamily; font.pixelSize: Style.font.body; font.bold: true }
                Repeater {
                  model: parent.gpu.temps
                  StatRow { required property var modelData; label: "  " + modelData.label; value: root.c(modelData.value) }
                }
                StatRow { visible: parent.gpu.load !== null; label: "  Load"; value: parent.gpu.load !== null ? parent.gpu.load + "%" : "--" }
                StatRow {
                  visible: parent.gpu.fan_rpm !== null
                  label: "  Fan"
                  value: parent.gpu.fan_rpm + " RPM" + (parent.gpu.fan_duty !== null ? "  ·  " + parent.gpu.fan_duty + "%" : "")
                }
              }
            }
            StatRow { label: "Memory modules"; value: root.snapshot.ok && root.snapshot.memory.length ? root.snapshot.memory.map(root.c).join("  ·  ") : "--" }
            Repeater {
              model: root.snapshot.ok ? root.snapshot.nvmes : []
              StatRow { required property var modelData; label: modelData.name; value: root.c(modelData.temp) }
            }
            StatRow { label: "Motherboard sensors"; value: root.snapshot.ok ? root.c(root.snapshot.board.temp1) + "  ·  " + root.c(root.snapshot.board.temp2) : "--" }
          }

          PanelSeparator { foreground: root.fg }

          Column {
            width: parent.width
            spacing: Style.space(7)
            PanelSectionHeader { text: "CPU STATE"; foreground: root.fg; fontFamily: root.fontFamily }
            StatRow { label: "Usage"; value: root.snapshot.ok ? root.snapshot.cpu.load.toFixed(1) + "%" : "--" }
            StatRow { label: "Clock average"; value: root.snapshot.ok ? root.ghz(root.snapshot.cpu.freq_avg) : "--" }
            StatRow { label: "Clock range"; value: root.snapshot.ok ? root.ghz(root.snapshot.cpu.freq_min) + " – " + root.ghz(root.snapshot.cpu.freq_max) : "--" }
            StatRow { label: "Package power"; value: root.snapshot.ok && root.snapshot.cpu.power !== null ? root.snapshot.cpu.power.toFixed(1) + " W" : "--" }
          }

          PanelSeparator { foreground: root.fg }

          Column {
            width: parent.width
            spacing: Style.space(8)

            Item {
              width: parent.width
              implicitHeight: fanHeader.implicitHeight
              PanelSectionHeader { id: fanHeader; text: "FAN CONTROL"; foreground: root.fg; fontFamily: root.fontFamily; anchors.left: parent.left }
              Text {
                textFormat: Text.PlainText
                anchors.right: parent.right
                text: root.busy
                  ? "APPLYING…"
                  : (root.snapshot.backend !== "direct"
                    ? "READ ONLY"
                    : (!root.controllable ? "NO CONTROLLER" : (root.manualMode ? "MANUAL" : "OPTIMIZED")))
                color: !root.controllable && root.snapshot.backend === "direct" ? root.urgentColor : Qt.darker(root.fg, 1.4)
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }

            FanSlider {
              id: cpuFanRow
              title: "CPU fan"
              duty: root.fanDuty("cpu") !== null || root.roleControllable("cpu") ? root.cpuPreview : null
              rpm: root.fanRpm("cpu")
              controllable: root.roleControllable("cpu")
              minimum: 5
              hasCursor: root.cursorActive && root.focusSection === "cpuFan"
              onHovered: function() { root.cursorActive = true; root.focusSection = "cpuFan" }
              onPreviewChanged: function(value) { root.cpuPreview = value }
              onCommitted: function(value) { root.cpuPreview = value; root.runAction(["manual", "cpu", String(value)]) }
            }

            FanSlider {
              id: caseFanRow
              title: "Case fan"
              duty: root.fanDuty("case") !== null || root.roleControllable("case") ? root.casePreview : null
              rpm: root.fanRpm("case")
              controllable: root.roleControllable("case")
              minimum: 5
              hasCursor: root.cursorActive && root.focusSection === "caseFan"
              onHovered: function() { root.cursorActive = true; root.focusSection = "caseFan" }
              onPreviewChanged: function(value) { root.casePreview = value }
              onCommitted: function(value) { root.casePreview = value; root.runAction(["manual", "case", String(value)]) }
            }

            PanelSectionHeader { text: "PROFILE"; foreground: root.fg; fontFamily: root.fontFamily }
            Flow {
              width: parent.width
              spacing: Style.space(6)
              Repeater {
                model: root.presetIds
                Button {
                  required property string modelData
                  text: root.preset(modelData).name
                  selected: root.selectedPreset === modelData
                  enabled: root.controllable && !root.busy
                  bordered: true
                  foreground: root.fg
                  fontFamily: root.fontFamily
                  onClicked: root.selectPreset(modelData)
                }
              }
            }

            Button {
              width: parent.width
              text: root.curveEditorOpen ? "Hide curve editor" : "Edit fan curves"
              bordered: true
              foreground: root.fg
              fontFamily: root.fontFamily
              onClicked: root.curveEditorOpen = !root.curveEditorOpen
            }

            Column {
              width: parent.width
              spacing: Style.space(6)
              visible: root.curveEditorOpen
              RowLayout {
                width: parent.width
                spacing: Style.space(8)
                TextField {
                  id: presetNameField
                  Layout.fillWidth: true
                  text: root.presetName
                  color: root.fg
                  placeholderText: "Preset name"
                  selectByMouse: true
                  onTextEdited: root.presetName = text
                }
                Button {
                  text: "Save profile"
                  iconText: "󰆓"
                  bordered: true
                  enabled: root.controllable && !root.busy && root.presetName.trim() !== ""
                  foreground: root.fg
                  fontFamily: root.fontFamily
                  onClicked: root.savePreset()
                }
              }
              CurveEditor { role: "cpu"; title: "CPU curve"; points: root.editCurves.cpu }
              CurveEditor { role: "case"; title: "Case curve"; points: root.editCurves.case }
              Text {
                textFormat: Text.PlainText
                width: parent.width
                text: "Each curve is interpolated between points. Keep the first point at 0°C; later temperatures must increase."
                color: Qt.darker(root.fg, 1.5)
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.Wrap
              }
            }

            RowLayout {
              width: parent.width
              spacing: Style.space(8)
              Button {
                Layout.fillWidth: true
                text: "Restore selected"
                iconText: "󰑐"
                bordered: true
                enabled: root.controllable && !root.busy
                hasCursor: root.cursorActive && root.focusSection === "restore"
                foreground: root.fg
                fontFamily: root.fontFamily
                onHovered: function(on) { if (on) { root.cursorActive = true; root.focusSection = "restore" } }
                onClicked: root.selectPreset(root.selectedPreset)
              }
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              visible: root.activeNotice !== ""
              text: root.activeNotice
              color: root.activeNoticeError ? root.urgentColor : Qt.darker(root.fg, 1.35)
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: "Manual settings stay active until you restore a profile. At 85°C the selected profile takes over automatically for safety."
              color: Qt.darker(root.fg, 1.5)
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
            }
          }
        }
      }
    }
  }

  component StatRow: Item {
    property string label: ""
    property string value: ""
    width: parent ? parent.width : 0
    implicitHeight: Math.max(statLabel.implicitHeight, statValue.implicitHeight)
    Text { id: statLabel; textFormat: Text.PlainText; anchors.left: parent.left; text: parent.label; color: root.fg; font.family: root.fontFamily; font.pixelSize: Style.font.body }
    Text { id: statValue; textFormat: Text.PlainText; anchors.right: parent.right; text: parent.value; color: Qt.darker(root.fg, 1.3); font.family: root.fontFamily; font.pixelSize: Style.font.body; font.bold: true }
  }

  component FanSlider: Column {
    id: fanControl
    property string title: ""
    property var duty: null
    property var rpm: null
    property bool controllable: false
    property int minimum: 5
    property bool hasCursor: false
    property alias dragging: fanSlider.dragging
    signal previewChanged(int value)
    signal committed(int value)
    signal hovered()
    width: parent ? parent.width : 0
    spacing: Style.space(3)
    Item {
      width: parent.width
      implicitHeight: Math.max(fanName.implicitHeight, fanValue.implicitHeight)
      Text { id: fanName; textFormat: Text.PlainText; anchors.left: parent.left; text: fanControl.title; color: root.fg; font.family: root.fontFamily; font.pixelSize: Style.font.body; font.bold: true }
      Text {
        id: fanValue
        textFormat: Text.PlainText
        anchors.right: parent.right
        text: (fanControl.duty !== null && fanControl.duty !== undefined ? fanControl.duty + "%" : "--")
          + "  ·  "
          + (fanControl.rpm !== null && fanControl.rpm !== undefined ? fanControl.rpm + " RPM" : "-- RPM")
        color: Qt.darker(root.fg, 1.3)
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
      }
    }
    CursorSurface {
      width: parent.width
      height: fanSlider.implicitHeight + Style.spacing.controlGap
      hasCursor: fanControl.hasCursor
      foreground: root.fg
      outline: true
      PanelSlider {
        id: fanSlider
        bar: root.bar
        anchors.fill: parent
        anchors.leftMargin: Style.space(6)
        anchors.rightMargin: Style.space(6)
        minimum: fanControl.minimum
        maximum: 100
        step: 5
        integer: true
        tickCount: 5
        value: fanControl.duty !== null && fanControl.duty !== undefined ? Number(fanControl.duty) : fanControl.minimum
        enabled: fanControl.controllable && !root.busy && root.cpuTemp < 85
        onMoved: function(value) { fanControl.previewChanged(Math.round(value / 5) * 5) }
        onReleased: function(value) { fanControl.committed(Math.round(value / 5) * 5) }
      }
      HoverHandler { onHoveredChanged: if (hovered) fanControl.hovered() }
    }
  }

  component CurveEditor: Column {
    id: curveEditor
    property string role: "cpu"
    property string title: "Curve"
    property var points: []
    width: parent ? parent.width : 0
    spacing: Style.space(5)
    Text { textFormat: Text.PlainText; text: curveEditor.title; color: root.fg; font.family: root.fontFamily; font.pixelSize: Style.font.body; font.bold: true }
    Repeater {
      model: curveEditor.points.length
      Column {
        required property int index
        property var point: curveEditor.points[index]
        width: curveEditor.width
        spacing: Style.space(2)
        RowLayout {
          width: parent.width
          height: Style.space(32)
          spacing: Style.space(3)
          Text {
            textFormat: Text.PlainText
            text: "Point " + (index + 1)
            color: root.fg
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
            Layout.preferredWidth: Style.space(54)
          }
          RowLayout {
            spacing: Style.space(5)
            TextField {
              id: temperatureField
              Layout.preferredWidth: Style.space(84)
              Layout.minimumWidth: Style.space(84)
              Layout.maximumWidth: Style.space(84)
              Layout.preferredHeight: Style.space(32)
              Layout.minimumHeight: Style.space(32)
              text: String(point[0])
              color: root.fg
              enabled: index > 0
              selectByMouse: true
              horizontalAlignment: TextInput.AlignHCenter
              validator: IntValidator { bottom: index > 0 ? curveEditor.points[index - 1][0] + 1 : 0; top: index + 1 < curveEditor.points.length ? curveEditor.points[index + 1][0] - 1 : 100 }
              onTextEdited: {
                var value = Number(text)
                var dutyValue = Number(dutyField.text)
                if (acceptableInput && !isNaN(value) && !isNaN(dutyValue)) root.stageCurvePoint(curveEditor.role, index, value, dutyValue)
              }
              onEditingFinished: {
                var value = Number(text)
                var dutyValue = Number(dutyField.text)
                if (!isNaN(value)) root.changeCurvePoint(curveEditor.role, index, value, !isNaN(dutyValue) ? dutyValue : point[1])
              }
            }
            Text { textFormat: Text.PlainText; text: "°C"; color: Qt.darker(root.fg, 1.35); font.family: root.fontFamily; font.pixelSize: Style.font.caption }
          }
          RowLayout {
            spacing: Style.space(5)
            TextField {
              id: dutyField
              Layout.preferredWidth: Style.space(84)
              Layout.minimumWidth: Style.space(84)
              Layout.maximumWidth: Style.space(84)
              Layout.preferredHeight: Style.space(32)
              Layout.minimumHeight: Style.space(32)
              text: String(point[1])
              color: root.fg
              selectByMouse: true
              horizontalAlignment: TextInput.AlignHCenter
              validator: IntValidator { bottom: 5; top: 100 }
              onTextEdited: {
                var value = Number(text)
                var tempValue = Number(temperatureField.text)
                if (acceptableInput && !isNaN(value) && !isNaN(tempValue)) root.stageCurvePoint(curveEditor.role, index, tempValue, value)
              }
              onEditingFinished: {
                var value = Number(text)
                var tempValue = Number(temperatureField.text)
                if (!isNaN(value)) root.changeCurvePoint(curveEditor.role, index, !isNaN(tempValue) ? tempValue : point[0], value)
              }
            }
            Text { textFormat: Text.PlainText; text: "%"; color: Qt.darker(root.fg, 1.35); font.family: root.fontFamily; font.pixelSize: Style.font.caption }
          }
        }
      }
    }
    Button {
      width: curveEditor.width
      text: "Add point"
      bordered: true
      enabled: curveEditor.points.length < 8 && curveEditor.points.length > 0 && curveEditor.points[curveEditor.points.length - 1][0] < 100
      foreground: root.fg
      fontFamily: root.fontFamily
      onClicked: root.addCurvePoint(curveEditor.role)
    }
  }
}
