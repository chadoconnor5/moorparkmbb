"""Film tracker, step 1: find and follow every player (and the ball) through a stretch of game film.

    python film_tracker/track.py <film.mp4> [--start 0:00] [--end 3:00] [--fps 10] [--model yolov8s.pt]
        -> <film>.tracks.json beside the film (open it with film_tracker/viewer.html, together with the film)

What it writes, sampled --fps times a second of film:
  * every person the detector sees, with a track id that follows the same person from frame to frame (ByteTrack),
    the box and the confidence; a track lost in traffic and found again within 1.5 s near the same spot with a
    similar jersey colour is joined back into one (stitch). The ball is asked for too (COCO "sports ball") but a
    small, blurred ball is rarely found: shots come from the play-by-play, not the ball;
  * the camera's movement: game film pans and zooms to follow the play, so each sampled frame carries the 3x3 matrix
    that maps its pixels onto the first frame's. Every frame of the film is matched to the one before on the gym's
    background (floor lines, walls, banners; players, the space under their feet and anything that never changes,
    like a scoreboard graphic, masked out) and fitted as a camera on a tripod: it only turns and zooms. The viewer's
    court calibration is made in first-frame pixels, so a dot on the court map stays put while the camera moves.
    12/12/2026, 30 s of Moorpark's home film (an elevated camera panning end to end): the whole stretch stitches into
    one view with the lines, logo and arcs lined up;
  * each track's jersey colour (the middle of its upper body), clustered into three groups (two teams + officials)
    as a first guess the viewer lets you correct.

Needs (on the PC): pip install ultralytics opencv-python lap  (the model weights download once on first use).
Speed: 30 s of 1174x660 film at 10 frames a second took about 2 minutes on a CPU with yolov8s at --imgsz 1280; a
graphics card (NVIDIA, with the CUDA build of torch) is many times faster. Do a game a few minutes at a time
(--start / --end), or yolov8n.pt for speed (misses more far-side players).
"""
import argparse
import json
import os
import sys
import time

import cv2
import numpy as np


def clock(s):
    """'1:23' / '83' / '1:02:03' -> seconds."""
    if s is None:
        return None
    parts = [float(p) for p in str(s).split(":")]
    out = 0.0
    for p in parts:
        out = out * 60 + p
    return out


def static_mask(cap, t0, t1, src_fps, n=40):
    """Pixels that never change over the clip (scoreboard bug, watermark, a broadcast's graphics): not the gym,
    so they're kept out of the camera matching (they'd say the camera never moved)."""
    span = (t1 if t1 else t0 + 60) - t0
    grabs = []
    for i in range(n):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int((t0 + span * i / n) * src_fps))
        ok, f = cap.read()
        if ok:
            grabs.append(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32))
    if len(grabs) < 5:
        return None
    still = (np.std(np.stack(grabs), axis=0) < 6).astype(np.uint8)
    still = cv2.morphologyEx(still, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))   # drop specks of plain wall
    return cv2.dilate(still, np.ones((15, 15), np.uint8)) > 0


def features(gray, boxes, still, orb):
    """Background features of a frame: players (and the static overlays) masked out."""
    mask = np.full(gray.shape, 255, np.uint8)
    if still is not None:
        mask[still] = 0
    for x1, y1, x2, y2 in boxes:   # the player, plus below his feet (shadow, his reflection on the floor)
        cv2.rectangle(mask, (int(x1) - 6, int(y1) - 6), (int(x2) + 6, int(y2 + .35 * (y2 - y1)) + 6), 0, -1)
    return orb.detectAndCompute(gray, mask)


def step_matches(prev, cur, bf):
    """Background points matched between the previous sampled frame and this one (RANSAC inliers): (cur, prev)."""
    (k0, d0), (k1, d1) = prev, cur
    if d1 is None or d0 is None or len(k1) < 12 or len(k0) < 12:
        return None
    good = [m for m, n in (p for p in bf.knnMatch(d1, d0, k=2) if len(p) == 2) if m.distance < 0.75 * n.distance]
    if len(good) < 12:
        return None
    src = np.float32([k1[m.queryIdx].pt for m in good])
    dst = np.float32([k0[m.trainIdx].pt for m in good])
    H, inl = cv2.findHomography(src.reshape(-1, 1, 2), dst.reshape(-1, 1, 2), cv2.RANSAC, 3.0)
    if H is None or inl is None or int(inl.sum()) < 10:
        return None
    keep = inl.ravel().astype(bool)
    return src[keep], dst[keep]


def K(f, cx, cy):
    return np.array([[f, 0, cx], [0, f, cy], [0, 0, 1.0]])


def rot_residual(params, f_prev, pc, pp, cx, cy):
    """A camera on a tripod only turns and zooms: prev pixel = K_prev . M . K_cur^-1 . cur pixel, M a rotation."""
    M = cv2.Rodrigues(np.array(params[:3]).reshape(3, 1))[0]
    Hm = K(f_prev, cx, cy) @ M @ np.linalg.inv(K(f_prev * np.exp(params[3]), cx, cy))
    q = np.c_[pc, np.ones(len(pc))] @ Hm.T
    return ((q[:, :2] / q[:, 2:3]) - pp).ravel()


def fit_rotation(f_prev, pc, pp, cx, cy, iters=12):
    """Rotation (3) + zoom (1) between two frames, Gauss-Newton with Huber weights (a few mismatches don't pull it)."""
    x = np.zeros(4)
    for _ in range(iters):
        r = rot_residual(x, f_prev, pc, pp, cx, cy)
        J = np.empty((len(r), 4))
        for j in range(4):
            dx = np.zeros(4); dx[j] = 1e-5
            J[:, j] = (rot_residual(x + dx, f_prev, pc, pp, cx, cy) - r) / 1e-5
        w = np.minimum(1.0, 2.0 / np.maximum(np.abs(r), 1e-9))   # Huber at 2 px
        A = J.T @ (J * w[:, None]) + 1e-6 * np.eye(4)
        step = np.linalg.solve(A, -J.T @ (w * r))
        x += step
        if np.abs(step).max() < 1e-7:
            break
    err = np.median(np.abs(rot_residual(x, f_prev, pc, pp, cx, cy)))
    return x, err


def guess_focal(pairs, W, cx, cy):
    """The lens's focal length (pixels): the one that makes the first steps' matches fit a pure turn best."""
    best = None
    for f in np.linspace(0.6, 3.0, 25) * W:
        e = sum(fit_rotation(f, pc, pp, cx, cy, iters=6)[1] for pc, pp in pairs)
        if best is None or e < best[0]:
            best = (e, f)
    return best[1]


def stitch(frames, colors, max_gap=1.5, max_px=120):
    """The tracker loses a player behind a screen or in a crowd and gives him a new id when he reappears; join a
    track that ends to one that starts soon after near the same spot (first-frame pixels, so the camera's movement
    doesn't count) with a similar jersey colour. Returns {old id: kept id}."""
    span, pos = {}, {}
    for fr in frames:
        C = np.array(fr["cam"]).reshape(3, 3)
        for tid, c, x1, y1, x2, y2, _ in fr["d"]:
            if c or tid < 0:
                continue
            q = C @ [(x1 + x2) / 2, y2, 1]
            p = (q[0] / q[2], q[1] / q[2])
            s0 = span.setdefault(tid, [fr["t"], fr["t"]]); s0[1] = fr["t"]
            pos.setdefault(tid, [p, p])[1] = p
    med = {tid: np.median(np.array(v), axis=0) for tid, v in colors.items() if v}
    cand = []
    for a in span:
        for b in span:
            gap = span[b][0] - span[a][1]
            if a == b or not (0 < gap <= max_gap):
                continue
            d = float(np.hypot(*(np.subtract(pos[b][0], pos[a][1]))))
            if d > max_px * (0.5 + gap):
                continue
            cd = float(np.linalg.norm(med[a] - med[b])) if a in med and b in med else 40.0
            if cd > 60:
                continue
            cand.append((d / max_px + gap + cd / 60, a, b))
    nxt, prv = {}, {}
    for _, a, b in sorted(cand):
        if a in nxt or b in prv:
            continue
        nxt[a], prv[b] = b, a
    root = {}
    for tid in span:
        r = tid
        while r in prv:
            r = prv[r]
        root[tid] = r
    return root


class Camera:
    """Follows the camera through every frame of the film (small steps match far better than one per sample).
    The first 20 steps are held until the lens's focal length is guessed, then each step is chained on."""

    def __init__(self, W, H, still):
        self.sc = min(1.0, 960 / W)                       # matched at 960 wide at most
        self.cx, self.cy = W / 2, H / 2
        self.still = None if still is None else cv2.resize(still.astype(np.uint8), None, fx=self.sc, fy=self.sc) > 0
        self.orb, self.bf = cv2.ORB_create(1500), cv2.BFMatcher(cv2.NORM_HAMMING)
        self.prev, self.held = None, []
        self.f0 = None
        self.R, self.f = np.eye(3), None
        self.lost = 0
        self.ok = True

    def feed(self, frame, boxes, tag=None):
        """One frame of film; tag (a sampled frame's record) gets its cam / ok once the position is known."""
        g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if self.sc < 1:
            g = cv2.resize(g, None, fx=self.sc, fy=self.sc, interpolation=cv2.INTER_AREA)
        feat = features(g, [[v * self.sc for v in b] for b in boxes], self.still, self.orb)
        pair = step_matches(self.prev, feat, self.bf) if self.prev is not None else None
        self.prev = feat
        if pair is not None:
            pair = (pair[0] / self.sc, pair[1] / self.sc)
        if self.f0 is None:
            self.held.append((pair, tag))
            if sum(p is not None for p, _ in self.held) >= 20:
                self.settle()
            return
        self.step(pair)
        self.mark(tag)

    def mark(self, tag):
        if tag is not None:
            tag["cam"], tag["ok"] = self.matrix(), self.ok

    def settle(self):
        usable = [p for p, _ in self.held if p is not None]
        self.f0 = guess_focal(usable[:20], 2 * self.cx, self.cx, self.cy) if usable else 2.4 * self.cx
        self.f = self.f0
        held, self.held = self.held, []
        for i, (p, tag) in enumerate(held):
            if i:
                self.step(p)
            self.mark(tag)

    def step(self, pair):
        self.ok = False
        if pair is not None and len(pair[0]) >= 10:
            x, err = fit_rotation(self.f, *pair, self.cx, self.cy)
            if err < 3 and abs(x[3]) < 0.15:
                self.R = cv2.Rodrigues(x[:3].reshape(3, 1))[0].T @ self.R
                self.f *= np.exp(x[3])
                self.ok = True
        if not self.ok:
            self.lost += 1   # holds the last position

    def matrix(self):
        """This frame's pixels -> the first frame's (3x3, row-major)."""
        m = K(self.f0, self.cx, self.cy) @ self.R.T @ np.linalg.inv(K(self.f, self.cx, self.cy))
        return [round(v, 6) for v in (m / m[2, 2]).flatten().tolist()]


def torso_color(frame, box):
    x1, y1, x2, y2 = [int(v) for v in box]
    w, h = x2 - x1, y2 - y1
    if w < 6 or h < 12:
        return None
    # the middle of the chest: 20-45% down the box, the middle half across (skips arms, background, numbers' edges)
    patch = frame[max(0, y1 + int(.2 * h)):max(0, y1 + int(.45 * h)), max(0, x1 + w // 4):max(0, x2 - w // 4)]
    if patch.size == 0:
        return None
    return np.median(patch.reshape(-1, 3), axis=0).tolist()   # BGR


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("film")
    ap.add_argument("--start", default="0")
    ap.add_argument("--end", default=None)
    ap.add_argument("--fps", type=float, default=10.0, help="frames analysed per second of film (default 10)")
    ap.add_argument("--model", default="yolov8s.pt", help="detector weights (yolov8n.pt faster, yolov8m.pt better)")
    ap.add_argument("--imgsz", type=int, default=1280, help="detector input size (bigger finds far-side players)")
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    from ultralytics import YOLO   # imported here so --help works without it

    cap = cv2.VideoCapture(a.film)
    if not cap.isOpened():
        sys.exit(f"can't open {a.film}")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    n_src = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    t0 = clock(a.start) or 0.0
    t1 = clock(a.end) if a.end else (n_src / src_fps if n_src else None)
    step = max(1, round(src_fps / a.fps))
    still = static_mask(cap, t0, t1, src_fps)
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(t0 * src_fps))

    model = YOLO(a.model)
    camera = Camera(W, H, still)
    frames, colors = [], {}
    boxes = []
    fi = int(t0 * src_fps)
    started = time.time()
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t = fi / src_fps
        if t1 is not None and t > t1:
            break
        sampled = (fi - int(t0 * src_fps)) % step == 0
        if sampled:
            res = model.track(frame, persist=True, classes=[0, 32], conf=a.conf, imgsz=a.imgsz,
                              tracker="bytetrack.yaml", verbose=False)[0]
            dets, boxes = [], []
            if res.boxes is not None and len(res.boxes):
                ids = res.boxes.id.int().tolist() if res.boxes.id is not None else [-1] * len(res.boxes)
                for tid, c, xyxy, cf in zip(ids, res.boxes.cls.int().tolist(), res.boxes.xyxy.tolist(),
                                            res.boxes.conf.tolist()):
                    dets.append([tid, c, *[round(v, 1) for v in xyxy], round(cf, 2)])
                    if c == 0:
                        boxes.append(xyxy)
                        if tid >= 0:
                            col = torso_color(frame, xyxy)
                            if col:
                                colors.setdefault(tid, []).append(col)
        rec = {"t": round(t, 3), "d": dets} if sampled else None
        camera.feed(frame, boxes, rec)     # every frame (boxes from the last sampled one)
        if sampled:
            frames.append(rec)
            if len(frames) % 50 == 0:
                el = time.time() - started
                print(f"  {t:7.1f}s of film  ({len(frames)} frames, {len(frames) / el:.1f}/s)", flush=True)
        fi += 1
    if camera.f0 is None:
        camera.settle()
    lost, f0 = camera.lost, camera.f0
    root = stitch(frames, colors)
    for fr in frames:
        for d in fr["d"]:
            d[0] = root.get(d[0], d[0])
    merged = {}
    for tid, v in colors.items():
        merged.setdefault(root.get(tid, tid), []).extend(v)
    colors = merged
    n_ids = len(set(root.values()))

    # Jersey colours: each track's median, then 3 groups (two teams + officials) by k-means in Lab colour space
    tracks = {}
    meds = {tid: np.median(np.array(v), axis=0) for tid, v in colors.items() if len(v) >= 3}
    if len(meds) >= 3:
        ids = list(meds)
        lab = cv2.cvtColor(np.uint8([[meds[i] for i in ids]]), cv2.COLOR_BGR2LAB)[0].astype(np.float32)
        _, lbl, _ = cv2.kmeans(lab, 3, None, (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 0.5), 8,
                               cv2.KMEANS_PP_CENTERS)
        for i, g in zip(ids, lbl.ravel().tolist()):
            b, gg, r = meds[i]
            tracks[str(i)] = {"rgb": [int(r), int(gg), int(b)], "group": int(g), "n": len(colors[i])}
    out = a.out or os.path.splitext(a.film)[0] + ".tracks.json"
    with open(out, "w") as f:
        json.dump({"film": os.path.basename(a.film), "w": W, "h": H, "focal": round(f0, 1), "src_fps": src_fps, "fps": src_fps / step,
                   "model": a.model, "frames": frames, "tracks": tracks}, f, separators=(",", ":"))
    print(f"{out}: {len(frames)} frames, {n_ids} player tracks ({len(root)} before joining), camera unmatched on {lost} frames "
          f"({time.time() - started:.0f}s)")


if __name__ == "__main__":
    main()
