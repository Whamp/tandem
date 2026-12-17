import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

// A session owns this window. It does not depend on notification delivery.
PanelWindow {
    id: panel
    anchors.top: true
    margins.top: 18
    implicitWidth: contents.implicitWidth + 40
    implicitHeight: Math.max(46, contents.implicitHeight + 22)
    color: "transparent"
    mask: Region {}
    exclusionMode: ExclusionMode.Ignore
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    WlrLayershell.namespace: "tandem-voice"

    readonly property string idle: Quickshell.env("TANDEM_IDLE")
    property string message: "Starting…"
    readonly property bool hearing: message === "Hearing speech"
    readonly property color accent: message.startsWith("Learning from you") ? "#ffac54" : hearing ? "#80c7ff" : "#76e8bd"

    FileView {
        id: status
        path: Quickshell.env("TANDEM_STATUS")
        watchChanges: true
        onFileChanged: reload()
        onLoaded: {
            const value = text().trim()
            if (!value) return
            panel.message = value
            reset.stop()
            if (value !== panel.idle && !panel.hearing && !value.endsWith("…"))
                reset.restart()
        }
    }

    Timer {
        id: reset
        interval: Math.max(2600, Math.min(12000, panel.message.length * 58))
        onTriggered: panel.message = panel.idle
    }

    Rectangle {
        anchors.fill: parent
        radius: 23
        color: "#171b26"
        border.width: 1
        border.color: "#546072"

        Row {
            id: contents
            anchors.centerIn: parent
            spacing: 12
            Row {
                anchors.verticalCenter: parent.verticalCenter
                spacing: 3
                Repeater {
                    model: [8, 16, 22, 13, 7]
                    Rectangle {
                        id: bar
                        required property int modelData
                        anchors.verticalCenter: parent.verticalCenter
                        width: 3
                        height: modelData
                        radius: 2
                        color: panel.accent
                        SequentialAnimation on scale {
                            running: panel.hearing
                            loops: Animation.Infinite
                            NumberAnimation { to: 0.5; duration: 130 + 6 * modelData }
                            NumberAnimation { to: 1; duration: 180 }
                            onRunningChanged: if (!running) bar.scale = 1
                        }
                    }
                }
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "Tandem"
                color: panel.accent
                font.pixelSize: 16
                font.weight: Font.DemiBold
            }
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: 1; height: 16; color: "#536073"
            }
            Text {
                text: panel.message
                textFormat: Text.PlainText
                width: Math.min(implicitWidth, 560)
                wrapMode: Text.Wrap
                maximumLineCount: 5
                elide: Text.ElideRight
                color: "#f1f4fc"
                font.pixelSize: 16
            }
        }
    }
}
