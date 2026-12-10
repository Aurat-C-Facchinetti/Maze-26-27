# -*- coding: utf-8 -*-
"""Script webcam HSV con output di debug (H,S,V medi per anello) per la taratura."""

import csv
import math
import time
import cv2
import numpy as np

# ---------------- CONFIGURAZIONE ----------------

PESI = {"blu": 2, "verde": 1, "giallo": 0, "rosso": -1, "nero": -2}

R_MIN = 25
N_ANGOLI = 24
DEBUG_CONSOLE = True        # stampa nel terminale a ogni frame (max ogni INTERVALLO_STAMPA s)
INTERVALLO_STAMPA = 0.5
FILE_CSV = "calibrazione_hsv.csv"

FASCE_ANELLI = [
    (0.04, 0.18),  # 1° anello (Centro - rosso)
    (0.23, 0.37),  # 2° anello (rosso)
    (0.43, 0.57),  # 3° anello (giallo)
    (0.63, 0.77),  # 4° anello (nero)
    (0.83, 0.96),  # 5° anello (Esterno - verde)
]

TRIG = [
    (math.cos(2 * math.pi * k / N_ANGOLI), math.sin(2 * math.pi * k / N_ANGOLI))
    for k in range(N_ANGOLI)
]


def bilancia_bianco(img_bgr):
    img_hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    sat = img_hsv[:, :, 1]
    val = img_hsv[:, :, 2]
    bianchi = (sat < 35) & (val > 160)
    if np.count_nonzero(bianchi) < (img_bgr.shape[0] * img_bgr.shape[1] * 0.04):
        return img_bgr
    rif = img_bgr[bianchi].reshape(-1, 3).astype(np.float32).mean(axis=0)
    media = rif.mean()
    if media < 1.0:
        return img_bgr
    guadagno = np.clip(media / np.maximum(rif, 1.0), 0.80, 1.20)
    out = img_bgr.astype(np.float32) * guadagno
    return np.clip(out, 0, 255).astype(np.uint8)


def classifica_hsv(hsv):
    h, s, v = int(hsv[0]), int(hsv[1]), int(hsv[2])
    if v < 65:
        return "nero"
    if s < 40 and v > 140:
        return "bianco"
    if s < 55 and v < 110:
        return "nero"
    if h <= 12 or h >= 165:
        return "rosso"
    elif h <= 38:
        if v < 85 or s < 60:
            return "nero"
        return "giallo"
    elif h <= 85:
        if s < 55 or v < 60:
            return "nero"
        return "verde"
    elif h <= 135:
        if s < 50:
            return "nero"
        return "blu"
    return "nero"


def hsv_medio_fascia(get_hsv_func, cx, cy, R, fascia):
    """Ritorna (H, S, V) medi della fascia. H e' media circolare (il rosso avvolge 179->0)."""
    r_min_p, r_max_p = fascia
    hs, ss, vs = [], [], []
    passi = 5
    for p in range(passi):
        r = R * (r_min_p + (r_max_p - r_min_p) * (p + 0.5) / passi)
        for c, s in TRIG:
            px = get_hsv_func(int(cx + r * c), int(cy + r * s))
            hs.append(int(px[0]))
            ss.append(int(px[1]))
            vs.append(int(px[2]))
    ang = np.array(hs, dtype=np.float32) * (2 * math.pi / 180.0)
    h_med = (math.atan2(np.sin(ang).mean(), np.cos(ang).mean()) % (2 * math.pi)) * 180.0 / (2 * math.pi)
    return float(h_med), float(np.mean(ss)), float(np.mean(vs))


def leggi_anelli_geometrici(get_hsv_func, cx, cy, R):
    """Ritorna (lista colori, lista (H,S,V) medi per anello)."""
    anelli, medie = [], []
    for fascia in FASCE_ANELLI:
        r_min_p, r_max_p = fascia
        voti = {}
        passi = 5
        for p in range(passi):
            r = R * (r_min_p + (r_max_p - r_min_p) * (p + 0.5) / passi)
            for c, s in TRIG:
                nome = classifica_hsv(get_hsv_func(int(cx + r * c), int(cy + r * s)))
                if nome and nome != "bianco":
                    voti[nome] = voti.get(nome, 0) + 1
        colore, mx = "nero", 0
        for nome, n in voti.items():
            if n > mx:
                mx, colore = n, nome
        anelli.append(colore)
        medie.append(hsv_medio_fascia(get_hsv_func, cx, cy, R, fascia))
    return anelli, medie


def punteggio(anelli):
    return sum(PESI.get(c, 0) for c in anelli)


def verifica_anelli_consecutivi(anelli):
    consecutivi = []
    for i in range(len(anelli) - 1):
        if anelli[i] == anelli[i + 1] and anelli[i] not in consecutivi:
            consecutivi.append(anelli[i])
    return consecutivi


def trova_target_opencv(img_bgr, img_hsv):
    sat = img_hsv[:, :, 1]
    val = img_hsv[:, :, 2]
    sfondo = (sat < 45) & (val > 120)
    mask = (~sfondo).astype(np.uint8) * 255
    kernel = np.ones((7, 7), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    migliore, best_score = None, 0
    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < 500:
            continue
        (x, y), radius = cv2.minEnclosingCircle(cnt)
        if radius < R_MIN:
            continue
        per = cv2.arcLength(cnt, True)
        if per == 0:
            continue
        circ = 4 * math.pi * area / (per * per)
        riempimento = area / (math.pi * radius * radius)
        if circ < 0.45 or riempimento < 0.50:
            continue
        score = area * circ * riempimento
        if score > best_score:
            best_score = score
            migliore = (x, y, radius)
    return migliore


def stampa_debug(anelli, medie, p_tot):
    print("-" * 60)
    for i, (nome, (h, s, v)) in enumerate(zip(anelli, medie), 1):
        print(f"Anello {i}: {nome:<7} H={h:6.1f}  S={s:6.1f}  V={v:6.1f}")
    print(f"Punteggio: {p_tot}")


def salva_csv(anelli, medie):
    nuovo = False
    try:
        with open(FILE_CSV, "r", encoding="utf-8"):
            pass
    except FileNotFoundError:
        nuovo = True
    with open(FILE_CSV, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if nuovo:
            w.writerow(["timestamp", "anello", "classificato", "H", "S", "V"])
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        for i, (nome, (h, s, v)) in enumerate(zip(anelli, medie), 1):
            w.writerow([ts, i, nome, f"{h:.1f}", f"{s:.1f}", f"{v:.1f}"])
    print(f"Valori salvati in {FILE_CSV}")


def main():
    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("Errore: Impossibile aprire la webcam.")
        return

    print("Webcam HSV avviata. 'q' esci | 'c' stampa HSV | 's' salva HSV su CSV")
    ultima_stampa = 0.0
    ultimo = None

    while True:
        ret, img_bgr = cap.read()
        if not ret:
            break

        img_bgr = bilancia_bianco(img_bgr)
        img_hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
        h, w = img_bgr.shape[:2]

        def get_hsv(x, y):
            x = max(0, min(w - 1, x))
            y = max(0, min(h - 1, y))
            return img_hsv[y, x]

        t = trova_target_opencv(img_bgr, img_hsv)
        ultimo = None

        if t is not None:
            cx, cy, R = t
            cv2.circle(img_bgr, (int(cx), int(cy)), int(R), (0, 255, 0), 2)
            cv2.circle(img_bgr, (int(cx), int(cy)), 3, (0, 0, 255), -1)

            anelli, medie = leggi_anelli_geometrici(get_hsv, cx, cy, R)
            p_tot = punteggio(anelli)
            ripetuti = verifica_anelli_consecutivi(anelli)
            ultimo = (anelli, medie, p_tot)

            cv2.putText(img_bgr, f"Punteggio: {p_tot}", (30, 40),
                        cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)

            for i, (nome, (hh, ss, vv)) in enumerate(zip(anelli, medie), 1):
                testo = f"{i}) {nome:<7} H{hh:5.1f} S{ss:5.1f} V{vv:5.1f}"
                cv2.putText(img_bgr, testo, (30, 70 + 24 * (i - 1)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3)
                cv2.putText(img_bgr, testo, (30, 70 + 24 * (i - 1)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)

            if ripetuti:
                cv2.putText(img_bgr, f"ATTENZIONE: Consecutivi {', '.join(ripetuti)}",
                            (30, 70 + 24 * 5 + 10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)

            if DEBUG_CONSOLE and time.time() - ultima_stampa > INTERVALLO_STAMPA:
                stampa_debug(anelli, medie, p_tot)
                ultima_stampa = time.time()
        else:
            cv2.putText(img_bgr, "Nessun bersaglio trovato", (30, 40),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)

        cv2.imshow("Riconoscimento Bersaglio - Webcam HSV", img_bgr)
        tasto = cv2.waitKey(1) & 0xFF
        if tasto == ord("q"):
            break
        elif tasto == ord("c") and ultimo:
            stampa_debug(*ultimo)
        elif tasto == ord("s") and ultimo:
            salva_csv(ultimo[0], ultimo[1])

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
