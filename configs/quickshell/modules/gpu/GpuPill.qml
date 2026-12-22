import QtQuick
import "../../Services"
import "../../Widgets"

StatusPill {
    id: gpuPill
    required property var bar
    required property var popup

    visible: Gpu.gpus.length > 0
    icon: "gpu"
    iconColor: Theme.fg0
    iconPx: Theme.fontSize - 1   // text label: just under value size, matches Rx/Tx
    value: {
        const g = Gpu.sel;
        if (!g) return "";
        const vram = g.vramTotal > 0 ? Gpu.fmtG(g.vramUsed) + "/" + Gpu.fmtG(g.vramTotal) : "";
        const busy = g.busy >= 0 ? g.busy + "%" : "--";
        return busy + (vram !== "" ? " · " + vram : "")
             + (Gpu.gpus.length > 1 ? " · " + Gpu.vendorName(g.vendor) : "");
    }
    valueColor: Gpu.sel && Gpu.sel.busy >= 0 ? Theme.loadColor(Gpu.sel.busy) : Theme.fg
    tooltip: "gpu — click for details" + (Gpu.gpus.length > 1 ? " & switching" : "")
    onClicked: bar.togglePopupAt(popup, gpuPill)
}
