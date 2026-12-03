# Riconoscimento faccine + comunicazione USB con Raspberry/PC - OpenMV H7 Plus
import sensor, time, math, pyb, ustruct, sys

# ---- Parametri riconoscimento ----------------------------------------
MIN_RING_PIX  = 800
RING_DENSITY  = 0.45
EYE_ELONG_MIN = 0.08
EYE_DENS_MIN  = 0.45
EYE_SIM_MIN   = 0.70
SEP_MIN, SEP_MAX = 0.30, 0.70
MOUTH_W_MIN, MOUTH_W_MAX = 0.8, 2.2
NB            = 7
RMS_MAX       = 0.012
C2_CURVE      = 0.008
C2_FLAT       = 0.006
VR_FLAT       = 0.15
VR_MAX        = 0.45
C1_MAX        = 0.03
STEP          = 2

HISTORY   = 5
MIN_VOTES = 3

# ---- Parametri USB / invio frame ---------------------------------------
RUN_AT_BOOT      = True    # True: il riconoscimento parte da solo all'accensione
MIN_BLOB_PIX     = 300     # un blob conta come "qualcosa" se ha almeno questi pixel
UNKNOWN_FRAMES   = 3       # frame consecutivi "blob ma nessuna faccina" prima di inviare
SEND_COOLDOWN_MS = 1500    # pausa minima tra due frame inviati
JPEG_QUALITY     = 80
DEBUG            = False   # True: manda info di debug via USB (messaggi tipo 'L')

# ---- Protocollo: header "<4sBL" = magic 'OMV1', tipo, lunghezza payload --
MAGIC    = b"OMV1"
T_RESULT = 0x52   # 'R' testo: FELICE / TRISTE / NEUTRA / NONE (solo quando cambia)
T_STATUS = 0x53   # 'S' testo: RUNNING / STOPPED
T_FRAME  = 0x46   # 'F' immagine JPEG a colori
T_LOG    = 0x4C   # 'L' testo di debug / errori

# ---- LED ---------------------------------------------------------------
#  3 lampeggi blu all'avvio  = script partito
#  verde che lampeggia       = riconoscimento ATTIVO
#  blu: breve lampo ogni 1 s = riconoscimento FERMO (in attesa di START)
#  lampo bianco              = comando ricevuto / frame inviato
#  rosso che lampeggia       = ERRORE nello script (il testo va via USB, tipo 'L')
LED_R, LED_G, LED_B = pyb.LED(1), pyb.LED(2), pyb.LED(3)


def leds(r=0, g=0, b=0):
    LED_R.on() if r else LED_R.off()
    LED_G.on() if g else LED_G.off()
    LED_B.on() if b else LED_B.off()


def flash(r, g, b, ms=80):
    leds(r, g, b)
    pyb.delay(ms)
    leds(0, 0, 0)


hb_t = 0
hb_on = False


def heartbeat(running):
    global hb_t, hb_on
    now = time.ticks_ms()
    if running:
        if time.ticks_diff(now, hb_t) >= 300:
            hb_on = not hb_on
            hb_t = now
            leds(0, 1 if hb_on else 0, 0)
    else:
        if time.ticks_diff(now, hb_t) >= (100 if hb_on else 900):
            hb_on = not hb_on
            hb_t = now
            leds(0, 0, 1 if hb_on else 0)


for _ in range(3):                       # "sono partito"
    flash(0, 0, 1, 120)
    pyb.delay(120)

usb = pyb.USB_VCP()
usb.setinterrupt(-1)     # i byte 0x03 non devono interrompere lo script


def send_msg(t, payload, n=None):
    if n is None:
        n = len(payload)
    if not usb.isconnected():
        return False
    try:
        usb.send(ustruct.pack("<4sBL", MAGIC, t, n), timeout=500)
        usb.send(payload, timeout=3000)
        return True
    except OSError:
        return False


def send_text(t, s):
    return send_msg(t, s.encode())


def make_jpeg(img):
    try:
        return img.to_jpeg(quality=JPEG_QUALITY, copy=True)
    except (AttributeError, TypeError):
        return img.compressed(quality=JPEG_QUALITY)


def send_frame(img):
    jpg = make_jpeg(img)
    ok = send_msg(T_FRAME, jpg, jpg.size())
    flash(1, 1, 1, 60)
    return ok


rx = b""


def usb_read(n):
    """Legge fino a n byte gia' arrivati, senza usare recv(int)."""
    try:
        d = usb.read(n)
    except TypeError:
        buf = bytearray(n)
        k = usb.recv(buf, timeout=0)
        d = bytes(buf[:k]) if k else b""
    return d if d else b""


def poll_commands():
    """Legge comandi testuali terminati da \\n: START, STOP, STATUS, SNAP."""
    global rx
    cmds = []
    guard = 0
    while usb.any() and guard < 10:        # leggo a blocchi finche' c'e' qualcosa
        rx += usb_read(64)
        guard += 1
    if len(rx) > 64:
        rx = b""
    while b"\n" in rx:
        line, rx = rx.split(b"\n", 1)
        line = line.strip().upper()
        if line:
            cmds.append(line)
    return cmds


def analyze(ring, inner, mouth_points):
    if len(inner) != 3:
        return None, "blob interni: %d (servono 3)" % len(inner)

    best = None
    for k in range(3):
        m = inner[k]
        e1, e2 = [b for i, b in enumerate(inner) if i != k]
        sx, sy = e2.cx() - e1.cx(), e2.cy() - e1.cy()
        sep = math.sqrt(sx * sx + sy * sy)
        mx = m.cx() - (e1.cx() + e2.cx()) / 2
        my = m.cy() - (e1.cy() + e2.cy()) / 2
        md = math.sqrt(mx * mx + my * my)
        if sep < 1 or md < 1:
            continue
        p1, p2 = e1.pixels(), e2.pixels()
        sim = min(p1, p2) / max(p1, p2)
        if sim < EYE_SIM_MIN:
            continue
        if min(e1.elongation(), e2.elongation()) < EYE_ELONG_MIN:
            continue
        if min(e1.density(), e2.density()) < EYE_DENS_MIN:
            continue
        score = abs((sx * mx + sy * my) / (sep * md))
        if best is None or score < best[0]:
            best = (score, e1, e2, m, sep, sim)
    if best is None:
        return None, "occhi non validi (simili/ellittici/pieni)"
    _, e1, e2, m, sep, sim = best

    if not (SEP_MIN < sep / ring.w() < SEP_MAX):
        return None, "distanza occhi/anello"

    ex, ey = (e2.cx() - e1.cx()) / sep, (e2.cy() - e1.cy()) / sep
    dx, dy = -ey, ex
    Ex, Ey = (e1.cx() + e2.cx()) / 2, (e1.cy() + e2.cy()) / 2
    if dx * (m.cx() - Ex) + dy * (m.cy() - Ey) < 0:
        dx, dy = -dx, -dy
    rx_, ry_ = dy, -dx

    us, vs = [], []
    for (px, py) in mouth_points(m):
        us.append((px - Ex) * rx_ + (py - Ey) * ry_)
        vs.append((px - Ex) * dx + (py - Ey) * dy)
    if len(us) < 20:
        return None, "bocca troppo piccola"
    umin, umax = min(us), max(us)
    W = umax - umin
    if not (MOUTH_W_MIN < W / sep < MOUTH_W_MAX):
        return None, "larghezza bocca %.2f" % (W / sep)

    sums, cnt = [0.0] * NB, [0] * NB
    for u, v in zip(us, vs):
        k = min(int((u - umin) / W * NB), NB - 1)
        sums[k] += v
        cnt[k] += 1
    if min(cnt) == 0:
        return None, "bocca discontinua"
    y = [sums[k] / cnt[k] / W for k in range(NB)]
    x = [k - (NB - 1) / 2.0 for k in range(NB)]
    s2 = sum((xi * xi - 4) ** 2 for xi in x)
    c2 = sum((xi * xi - 4) * yi for xi, yi in zip(x, y)) / s2
    c1 = sum(xi * yi for xi, yi in zip(x, y)) / sum(xi * xi for xi in x)
    c0 = sum(y) / NB - 4 * c2
    rms = math.sqrt(sum((yi - (c2 * xi * xi + c1 * xi + c0)) ** 2
                        for xi, yi in zip(x, y)) / NB)
    vr = (max(vs) - min(vs)) / W
    info = "c2=%.3f c1=%.3f rms=%.3f vr=%.2f" % (c2, c1, rms, vr)

    if rms > RMS_MAX or abs(c1) > C1_MAX or vr > VR_MAX:
        return None, "bocca non liscia/regolare " + info
    if c2 < -C2_CURVE:
        return "FELICE", info
    if c2 > C2_CURVE:
        return "TRISTE", info
    if abs(c2) < C2_FLAT and vr < VR_FLAT:
        return "NEUTRA", info
    return None, "curvatura ambigua " + info


def classify(gray):
    """gray = copia in scala di grigi del frame. Ritorna (etichetta, info, n_blob)."""
    th = gray.get_histogram().get_threshold().value()
    blobs = gray.find_blobs([(0, th)], pixels_threshold=20,
                            area_threshold=20, merge=False)
    nblob = len([b for b in blobs if b.pixels() >= MIN_BLOB_PIX])

    rings = [b for b in blobs if b.pixels() > MIN_RING_PIX
             and 0.6 < b.w() / b.h() < 1.8 and b.density() < RING_DENSITY]
    if not rings:
        return None, "anello non trovato", nblob
    ring = max(rings, key=lambda b: b.w() * b.h())
    inner = [b for b in blobs if b is not ring
             and b.x() > ring.x() and b.y() > ring.y()
             and b.x() + b.w() < ring.x() + ring.w()
             and b.y() + b.h() < ring.y() + ring.h()]

    def mouth_points(m):
        dark = set()
        for yy in range(m.y(), m.y() + m.h(), STEP):
            for xx in range(m.x(), m.x() + m.w(), STEP):
                if gray.get_pixel(xx, yy) <= th:
                    dark.add((xx, yy))
        if not dark:
            return []
        cx, cy = m.cx(), m.cy()
        start = min(dark, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
        seen = set([start])
        stack = [start]
        while stack:
            x, y = stack.pop()
            for ddx in (-STEP, 0, STEP):
                for ddy in (-STEP, 0, STEP):
                    q = (x + ddx, y + ddy)
                    if q in dark and q not in seen:
                        seen.add(q)
                        stack.append(q)
        return list(seen)

    label, info = analyze(ring, inner, mouth_points)
    return label, info, nblob


# ======================= programma principale ===========================
# Tutto dentro try: se qualcosa va storto il LED rosso lampeggia e l'errore
# viene mandato via USB (messaggio 'L'), invece di fermarsi in silenzio.
try:
    sensor.reset()
    sensor.set_pixformat(sensor.RGB565)      # frame a colori (il riconoscimento usa una copia grigia)
    sensor.set_framesize(sensor.QVGA)
    sensor.skip_frames(time=2000)
    sensor.set_auto_gain(False)
    sensor.set_auto_whitebal(False)

    clock = time.clock()
    running = RUN_AT_BOOT
    snap_req = False
    hist = []
    last_result = "NONE"
    unknown = 0
    last_sent = time.ticks_add(time.ticks_ms(), -SEND_COOLDOWN_MS)

    def status():
        send_text(T_STATUS, "RUNNING" if running else "STOPPED")

    status()

    while True:
        for cmd in poll_commands():
            flash(1, 1, 1, 60)                       # comando ricevuto
            if cmd == b"START":
                running = True
                hist, unknown, last_result = [], 0, "NONE"
                status()
            elif cmd == b"STOP":
                running = False
                status()
            elif cmd == b"STATUS":
                status()
            elif cmd == b"SNAP":
                snap_req = True

        heartbeat(running)

        if not running and not snap_req:
            time.sleep_ms(20)
            continue

        clock.tick()
        img = sensor.snapshot()              # RGB565, a colori

        if snap_req:
            send_frame(img)
            snap_req = False
        if not running:
            continue

        gray = img.to_grayscale(copy=True)   # il riconoscimento lavora sulla copia
        label, info, nblob = classify(gray)

        hist.append(label)
        if len(hist) > HISTORY:
            hist.pop(0)
        best, n = None, 0
        for l in ("FELICE", "TRISTE", "NEUTRA"):
            c = hist.count(l)
            if c > n:
                best, n = l, c
        result = best if n >= MIN_VOTES else None

        name = result if result else "NONE"
        if name != last_result:
            send_text(T_RESULT, name)
            last_result = name

        # blob presente ma nessuna faccina riconosciuta -> manda il frame a colori
        if label is None and nblob > 0:
            unknown += 1
        else:
            unknown = 0
        if (unknown >= UNKNOWN_FRAMES and result is None
                and time.ticks_diff(time.ticks_ms(), last_sent) >= SEND_COOLDOWN_MS):
            send_frame(img)
            last_sent = time.ticks_ms()
            unknown = 0

        if DEBUG:
            send_text(T_LOG, "%s | %s | blob %d | fps %.1f" %
                      (label, info, nblob, clock.fps()))

except Exception as e:
    import io
    buf = io.StringIO()
    sys.print_exception(e, buf)
    msg = "ERRORE: " + buf.getvalue()
    k = 0
    while True:
        leds(1, 0, 0)
        pyb.delay(150)
        leds(0, 0, 0)
        pyb.delay(150)
        if k % 7 == 0:                       # ripeto l'errore ogni ~2 s
            send_text(T_LOG, msg)
        k += 1
