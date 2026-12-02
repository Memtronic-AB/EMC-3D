"""CSV, PNG and PDF export."""
from __future__ import annotations

import base64
import csv
import math

from .core.models import Measurement


def marker_rows(m: Measurement) -> list[list]:
    rows = []
    for i, mk in enumerate(m.markers, 1):
        lim = m.limit_qp_at(mk.freq_hz) if m.settings.limit else float("nan")
        rows.append([i, mk.freq_hz / 1e6, mk.peak_dbuvm, mk.qp_dbuvm, mk.rotation_deg, mk.pol,
                     mk.height_m, lim, m.margin_db(mk)])
    return rows


MARKER_HEADER = ["No", "Frequency (MHz)", "Peak (dBuV/m)", "Quasi-peak (dBuV/m)", "Rotation (deg)",
                 "Polarisation", "Height (m)", "QP limit (dBuV/m)", "Margin to limit (dB)"]


def _fmt(v, nd=2):
    return "" if isinstance(v, float) and math.isnan(v) else (f"{v:.{nd}f}" if isinstance(v, float) else str(v))


def export_markers_csv(m: Measurement, path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(MARKER_HEADER)
        for r in marker_rows(m):
            w.writerow([_fmt(v, 3 if i == 1 else 2) for i, v in enumerate(r)])


def export_traces_csv(m: Measurement, path: str) -> None:
    """Peak-hold envelope over all angles for every antenna position, plus the angle of the peak."""
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["Polarisation", "Height (m)", "Frequency (MHz)", "Peak envelope (dBuV/m)",
                    "Average envelope (dBuV/m)", "Angle of peak (deg)"])
        for s in m.sets:
            env = s.envelope()
            if env is None:
                continue
            mat = s.peak_matrix()
            ang = [s.angles[i] for i in mat.argmax(axis=0)]
            for k in range(len(s.freq_hz)):
                w.writerow([s.pol, f"{s.height_m:g}", f"{s.freq_hz[k] / 1e6:.4f}", f"{env[0][k]:.2f}",
                            f"{env[1][k]:.2f}", f"{ang[k]:g}"])


def save_png(widget, path: str) -> None:
    if not widget.grab().save(path, "PNG"):
        raise OSError(f"Could not write {path}")


def export_pdf(m: Measurement, plot_widget, path: str) -> None:
    from PySide6.QtCore import QBuffer, QIODevice, QMarginsF
    from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument

    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    plot_widget.grab().save(buf, "PNG")
    img = base64.b64encode(bytes(buf.data())).decode()
    s = m.settings
    lo, hi = s.frequency_range()
    rows = "".join(
        "<tr>" + "".join(f"<td align='right'>{_fmt(v, 3 if i == 1 else 2)}</td>" for i, v in enumerate(r)) + "</tr>"
        for r in marker_rows(m))
    head = "".join(f"<th>{h}</th>" for h in MARKER_HEADER)
    info = m.info
    html = f"""
    <h2>EMC-3D radiated emission report</h2>
    <p>Created: {info.get('created', '')} &nbsp; Software: {info.get('software', '')}<br/>
    Instrument: {info.get('idn', 'n/a')}<br/>
    Limit line: {s.limit_name or 'none'} &nbsp; Transducer: {info.get('transducer') or s.transducer_name or 'none'}<br/>
    Frequency range: {lo / 1e6:g}–{hi / 1e6:g} MHz &nbsp; Antenna positions:
    {', '.join(x.label for x in m.sets) or 'none'}</p>
    <p><img src="data:image/png;base64,{img}" width="680"/></p>
    <h3>Markers</h3>
    <table border="1" cellspacing="0" cellpadding="3" width="100%"><tr>{head}</tr>{rows}</table>
    """
    w = QPdfWriter(path)
    w.setPageSize(QPageSize(QPageSize.A4))
    w.setPageMargins(QMarginsF(15, 15, 15, 15), QPageLayout.Millimeter)
    doc = QTextDocument()
    doc.setHtml(html)
    doc.print_(w)
