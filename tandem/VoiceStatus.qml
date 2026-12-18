import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

// A session owns this window. It does not depend on notification delivery.
PanelWindow {
    id: panel
    anchors.top: true
    margins.top: 18
    implicitWidth: Math.max(180, contentBox.implicitWidth + (expanded ? 40 : 40))
    implicitHeight: Math.max(46, contentBox.implicitHeight + (expanded ? 28 : 22))
    color: "transparent"
    mask: Region {}
    exclusionMode: ExclusionMode.Ignore
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    WlrLayershell.namespace: "tandem-voice"

    readonly property string idle: Quickshell.env("TANDEM_IDLE")
    property string message: "Starting…"
    readonly property bool hearing: message === "Hearing speech"
    readonly property bool learning: message.startsWith("Learning from you")
    readonly property bool expanded: !hearing && !learning && (message.indexOf("\n") !== -1 || message.length > 78)
    readonly property color accent: learning ? "#ffac54" : hearing ? "#80c7ff" : "#76e8bd"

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
        interval: panel.expanded
            ? Math.max(8000, Math.min(25000, panel.message.length * 70))
            : Math.max(2600, Math.min(12000, panel.message.length * 58))
        onTriggered: panel.message = panel.idle
    }

    Rectangle {
        anchors.fill: parent
        radius: panel.expanded ? 16 : 23
        color: "#171b26"
        border.width: 1
        border.color: panel.expanded ? "#64748b" : "#546072"

        Item {
            id: contentBox
            anchors.centerIn: parent
            implicitWidth: panel.expanded ? cardColumn.implicitWidth : pillRow.implicitWidth
            implicitHeight: panel.expanded ? cardColumn.implicitHeight : pillRow.implicitHeight

            Row {
                id: pillRow
                visible: !panel.expanded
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
                    width: 1
                    height: 16
                    color: "#536073"
                }
                Text {
                    text: panel.message
                    textFormat: Text.PlainText
                    width: Math.min(implicitWidth, 560)
                    wrapMode: Text.Wrap
                    maximumLineCount: 3
                    elide: Text.ElideRight
                    color: "#f1f4fc"
                    font.pixelSize: 16
                }
            }

            Column {
                id: cardColumn
                visible: panel.expanded
                spacing: 8
                width: 580

                Row {
                    spacing: 8
                    Row {
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 3
                        Repeater {
                            model: [6, 12, 16, 10, 5]
                            Rectangle {
                                required property int modelData
                                anchors.verticalCenter: parent.verticalCenter
                                width: 3
                                height: modelData
                                radius: 2
                                color: panel.accent
                            }
                        }
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Tandem"
                        color: panel.accent
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                    }
                }

                Rectangle {
                    width: parent.width
                    height: 1
                    color: "#334155"
                }

                Text {
                    id: cardBody
                    width: parent.width
                    text: panel.message
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    maximumLineCount: 14
                    elide: Text.ElideRight
                    lineHeight: 1.3
                    color: "#f1f4fc"
                    font.pixelSize: 15
                }
            }
        }
    }
}
