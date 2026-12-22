import QtQuick
import QtQuick.Layouts
import "../Services"

// Root is a plain Item: a MouseArea child of a RowLayout would be
// layout-managed (anchors on it = undefined behavior + a phantom slot).
Item {
    id: chipStat
    property string icon
    property string value
    property string tooltip: ""
    property int iconPx: Theme.fontSize   // emoji default; text icons override
    property color valueColor: Theme.fg
    readonly property var winRef: Window.window

    implicitWidth: chipRow.implicitWidth
    implicitHeight: chipRow.implicitHeight

    RowLayout {
        id: chipRow
        anchors.verticalCenter: parent.verticalCenter
        spacing: 5
        Text {
            text: chipStat.icon
            color: Theme.fg0
            font { family: Theme.fontFamily; bold: true; pixelSize: chipStat.iconPx }
        }
        Text {
            text: chipStat.value
            color: chipStat.valueColor
            font { family: Theme.fontFamily; bold: true; pixelSize: Theme.fontSize }
        }
    }

    MouseArea {
        id: chipMa
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.NoButton
        onContainsMouseChanged: if (!containsMouse) TipSvc.hide()
    }
    Timer {
        interval: 600
        running: chipMa.containsMouse && chipStat.tooltip !== ""
        onTriggered: TipSvc.show(chipStat.tooltip,
            chipStat.mapToItem(null, 0, 0).x + chipStat.width / 2,
            chipStat.winRef && chipStat.winRef.screen
                ? chipStat.winRef.screen.name : "")
    }
}
