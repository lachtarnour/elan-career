import QtQuick
import QtQuick.Layouts

Rectangle {
    id: root
    default property alias actions: actionFlow.data
    property int selectedCount: 0
    property string emptyText: ""
    readonly property real availableWidth: Math.max(0, layout.width)
    readonly property bool stacked: selectedCount > 0
        && availableWidth < summary.implicitWidth + actionFlow.preferredWidth + layout.columnSpacing

    implicitHeight: stacked ? summary.implicitHeight + actionFlow.implicitHeight + 18 : 48
    radius: 13
    color: selectedCount > 0 ? "#252039" : Theme.surfaceMuted
    border.color: selectedCount > 0 ? Theme.accentLine : Theme.line

    Rectangle {
        visible: root.selectedCount > 0
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: 3
        height: 24
        radius: 2
        color: Theme.accentBright
    }

    Text {
        visible: root.selectedCount === 0
        anchors.left: parent.left
        anchors.leftMargin: 14
        anchors.verticalCenter: parent.verticalCenter
        text: root.emptyText
        color: Theme.inkMuted
        font.pixelSize: 11
    }

    GridLayout {
        id: layout
        anchors.fill: parent
        anchors.leftMargin: 12
        anchors.rightMargin: 8
        columns: root.stacked ? 1 : 2
        columnSpacing: 8
        rowSpacing: 4
        visible: root.selectedCount > 0

        RowLayout {
            id: summary
            Layout.fillWidth: true
            spacing: 8
            Rectangle {
                Layout.preferredWidth: 28
                Layout.preferredHeight: 28
                radius: 9
                color: Theme.accentSoft
                border.color: Theme.accentLine
                Text {
                    anchors.centerIn: parent
                    text: root.selectedCount > 999 ? "999+" : root.selectedCount
                    color: Theme.accentDark
                    font.pixelSize: 11
                    font.weight: Font.Bold
                }
            }
            Text {
                text: root.selectedCount + (root.selectedCount === 1
                    ? " offre sélectionnée" : " offres sélectionnées")
                color: Theme.ink
                font.pixelSize: 12
                font.weight: Font.DemiBold
            }
            Item { Layout.fillWidth: true }
        }

        Flow {
            id: actionFlow
            readonly property real preferredWidth: {
                var width = 0
                var count = 0
                for (var i = 0; i < children.length; ++i) {
                    if (!children[i].visible) continue
                    width += children[i].implicitWidth
                    count += 1
                }
                return width + Math.max(0, count - 1) * spacing
            }

            Layout.preferredWidth: Math.min(root.availableWidth, preferredWidth)
            Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
            spacing: 8
        }
    }
}
