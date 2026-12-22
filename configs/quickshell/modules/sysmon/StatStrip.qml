import QtQuick
import QtQuick.Layouts
import "../../Services"
import "../../Widgets"

// The original SysChip visuals, display-only: no popup, no click, no btop.
Rectangle {
    id: statStrip
    implicitWidth: chipRow.implicitWidth + 20
    implicitHeight: 30
    radius: 4
    color: "transparent"

    RowLayout {
        id: chipRow
        anchors.centerIn: parent
        spacing: 12

        // values tinted by Theme.loadColor; net has no "load", so it stays
        // cream and turns red only at link saturation
        readonly property real netSat: 50 * 1048576   // bytes/s

        ChipStat {
            tooltip: "cpu usage · clock"
            icon: "🔲"
            value: Math.round(SysMon.cpuPct) + "%"
                   + (SysMon.cpuMhz > 0 ? " " + (SysMon.cpuMhz / 1000).toFixed(1) + "GHz" : "")
            valueColor: Theme.loadColor(SysMon.cpuPct)
        }
        ChipStat {
            tooltip: "memory used / total"
            icon: "🧠"
            value: SysMon.memUsedG.toFixed(1) + "/" + SysMon.memTotalG.toFixed(0) + "G"
            valueColor: Theme.loadColor(SysMon.memPct)
        }
        ChipStat {
            tooltip: "disk used / total (all local disks)"
            icon: "💾"
            value: SysMon.diskUsed + "/" + SysMon.diskTotal
            valueColor: Theme.loadColor(SysMon.diskPct)
        }
        ChipStat {
            tooltip: "net download"
            icon: "Rx"
            iconPx: Theme.fontSize - 1
            value: SysMon.fmtRateShort(SysMon.netRx)
            valueColor: SysMon.netRx > chipRow.netSat ? Theme.red : Theme.fg
        }
        ChipStat {
            tooltip: "net upload"
            icon: "Tx"
            iconPx: Theme.fontSize - 1
            value: SysMon.fmtRateShort(SysMon.netTx)
            valueColor: SysMon.netTx > chipRow.netSat ? Theme.red : Theme.fg
        }
    }
}
