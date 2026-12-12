"""Film tracker, step 3 (optional): a video of the film with the tracking drawn on it, to share or show the team.

    python film_tracker/render.py <film.mp4> <film.tracks.json> <film.film_work.json> [--out out.mp4] [--start 0:10 --end 0:40]

The work file is what the viewer's "Save work" downloads (court calibration, who each track is, team colours).
Draws a ring under every player on the court (team colour, his number once tagged) and a court map in the corner
with everyone's spot. Off-court people (bench, crowd) are left out once the court is calibrated.
"""
import argparse
import json

import cv2
import numpy as np

from track import clock

FT, FW = 94.0, 50.0
DEFAULT = {"visitor": "#ff7b54", "home": "#4ea1ff", "ref": "#cfcfcf"}


def bgr(hexcol):
    h = hexcol.lstrip("#")
    return int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16)


def court_lines():
    def arc(cx, cy, r, a0, a1, n=40):
        return [(cx + r * np.cos(a0 + (a1 - a0) * k / n), cy + r * np.sin(a0 + (a1 - a0) * k / n)) for k in range(n + 1)]
    L = [[(0, 0), (94, 0), (94, 50), (0, 50), (0, 0)], [(47, 0), (47, 50)], arc(47, 25, 6, 0, 2 * np.pi)]
    for b, s in ((0, 1), (94, -1)):
        cx = b + 19 * s
        L.append([(b, 19), (cx, 19), (cx, 31), (b, 31)])
        L.append([(cx + (x - cx) * s, y) for x, y in arc(cx, 25, 6, -np.pi / 2, np.pi / 2)])
        hx, r = b + 5.25 * s, 22.146
        ang = np.arcsin(21.65 / r)
        L.append([(b, 3.35)] + [(hx + (x - hx) * s, y) for x, y in arc(hx, 25, r, -ang, ang)] + [(b, 46.65)])
    return L


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("film")
    ap.add_argument("tracks")
    ap.add_argument("work")
    ap.add_argument("--out")
    ap.add_argument("--start")
    ap.add_argument("--end")
    a = ap.parse_args()

    TR = json.load(open(a.tracks))
    work = json.load(open(a.work))
    W = work.get("work", work)
    assign, groups, colors = W.get("assign", {}), W.get("groups", {}), {**DEFAULT, **W.get("colors", {})}
    anchors = []
    for s in W.get("calib", []):
        if len(s) >= 4:
            H, _ = cv2.findHomography(np.float32([p["img"] for p in s]), np.float32([p["court"] for p in s]), 0)
            anchors.append((float(np.mean([p["t"] for p in s])), H))
    frames = TR["frames"]
    ts = np.array([f["t"] for f in frames])

    def team(tid):
        x = assign.get(str(tid))
        if x:
            return x.get("team") or x.get("role")
        g = TR["tracks"].get(str(tid))
        return groups.get(str(g["group"]), "none") if g else "none"

    def label(tid):
        x = assign.get(str(tid)) or {}
        if x.get("role") == "ref":
            return "REF"
        n = x.get("name", "")
        return n[1:].split(" ")[0] if n.startswith("#") else ""

    def to_court(fr, x, y):
        if not anchors:
            return None
        H = min(anchors, key=lambda h: abs(h[0] - fr["t"]))[1]
        C = np.array(fr["cam"]).reshape(3, 3)
        q = C @ [x, y, 1]
        c = H @ [q[0] / q[2], q[1] / q[2], 1]
        return c[0] / c[2], c[1] / c[2]

    def people(t):
        """Every tracked person at time t: positions between two sampled frames are interpolated per track."""
        k = int(np.searchsorted(ts, t))
        f1 = frames[min(k, len(frames) - 1)]
        f0 = frames[max(k - 1, 0)]
        w = 0.0 if f1["t"] == f0["t"] else (t - f0["t"]) / (f1["t"] - f0["t"])
        A = {d[0]: d for d in f0["d"] if d[1] == 0}
        B = {d[0]: d for d in f1["d"] if d[1] == 0}
        near = f0 if w < .5 else f1
        out = []
        for tid in set(A) | set(B):
            if tid in A and tid in B:
                box = [A[tid][i] * (1 - w) + B[tid][i] * w for i in range(2, 6)]
            elif (tid in A and w < .5) or (tid in B and w >= .5):
                box = (A.get(tid) or B.get(tid))[2:6]
            else:
                continue
            out.append((tid, box, to_court(near, (box[0] + box[2]) / 2, box[3])))
        return out

    cap = cv2.VideoCapture(a.film)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    Wd, Hd = int(cap.get(3)), int(cap.get(4))
    t0 = clock(a.start) if a.start else frames[0]["t"]
    t1 = clock(a.end) if a.end else frames[-1]["t"]
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(t0 * fps))
    out = a.out or a.film.rsplit(".", 1)[0] + ".tracked.mp4"
    vw = cv2.VideoWriter(out, cv2.VideoWriter_fourcc(*"mp4v"), fps, (Wd, Hd))
    # court inset: a third of the width, bottom right
    cw = Wd // 3
    sc = cw / (FT + 6)
    ch = int((FW + 6) * sc)
    base = np.zeros((ch, cw, 3), np.uint8)
    base[:] = (87, 138, 180)
    cv2.rectangle(base, (int(3 * sc), int(3 * sc)), (int((FT + 3) * sc), int((FW + 3) * sc)), (102, 157, 201), -1)
    for seg in court_lines():
        pts = np.int32([[(x + 3) * sc, (y + 3) * sc] for x, y in seg])
        cv2.polylines(base, [pts], False, (255, 255, 255), 1, cv2.LINE_AA)
    fi = int(t0 * fps)
    while True:
        ok, img = cap.read()
        t = fi / fps
        if not ok or t > t1:
            break
        inset = base.copy()
        for tid, (x1, y1, x2, y2), c in people(t):
            tm = team(tid)
            if tm == "none" or (c is not None and not (-4 < c[0] < FT + 4 and -3 < c[1] < FW + 3)):
                continue
            col = bgr(colors.get(tm, "#888888"))
            lab = label(tid)
            cx = int((x1 + x2) / 2)
            cv2.ellipse(img, (cx, int(y2)), (max(8, int((x2 - x1) * .45)), max(4, int((x2 - x1) * .14))), 0, 0, 360, col, 2, cv2.LINE_AA)
            if lab:
                (tw, th), _ = cv2.getTextSize(lab, cv2.FONT_HERSHEY_SIMPLEX, .5, 1)
                cv2.circle(img, (cx, int(y1) - 14), max(tw, th) // 2 + 7, col, -1, cv2.LINE_AA)
                cv2.putText(img, lab, (cx - tw // 2, int(y1) - 14 + th // 2), cv2.FONT_HERSHEY_SIMPLEX, .5, (0, 0, 0), 1, cv2.LINE_AA)
            if c is not None:
                p = (int((c[0] + 3) * sc), int((c[1] + 3) * sc))
                r = 4 if tm == "ref" else 7
                cv2.circle(inset, p, r, col, -1, cv2.LINE_AA)
                cv2.circle(inset, p, r, (0, 0, 0), 1, cv2.LINE_AA)
                if lab and tm != "ref":
                    cv2.putText(inset, lab, (p[0] - 6, p[1] + 4), cv2.FONT_HERSHEY_SIMPLEX, .32, (0, 0, 0), 1, cv2.LINE_AA)
        if anchors:
            y0, x0 = Hd - ch - 10, Wd - cw - 10
            img[y0:y0 + ch, x0:x0 + cw] = cv2.addWeighted(img[y0:y0 + ch, x0:x0 + cw], .15, inset, .85, 0)
        vw.write(img)
        fi += 1
    vw.release()
    print(out)


if __name__ == "__main__":
    main()
