# -*- coding: utf-8 -*-
"""Funzioni di riconoscimento bersaglio (HSV)."""

import math
import cv2
import numpy as np

# ---------------- CONFIGURAZIONE ----------------

PESI = {"blu": 2, "verde": 1, "giallo": 0, "rosso": -1, "nero": -2}

R_MIN = 25
N_ANGOLI = 24

FASCE_ANELLI = [
    (0.04, 0.18),  # 1° anello (Centro - rosso)
    (0.23, 0.37),  # 2° anello (rosso)
    (0.43, 0.57),  # 3° anello (giallo)
    (0.63, 0.77),  # 4° anello (nero)
    (0.83, 0.96),  # 5° anello (Esterno - verde)
]

PASSI_INTERNI = 5

TRIG = [
    (math.cos(2 * math.pi * k / N_ANGOLI), math.sin(2 * math.pi * k / N_ANGOLI))
    for k in range(N_ANGOLI)
]


def bilancia_bianco(img_bgr):
    """Bilanciamento del bianco protetto: agisce solo se c'e' vero bianco."""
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

    guadagno = media / np.maximum(rif, 1.0)
    guadagno = np.clip(guadagno, 0.80, 1.20)

    out = img_bgr.astype(np.float32) * guadagno
    return np.clip(out, 0, 255).astype(np.uint8)


def classifica_hsv(hsv):
    """Classifica il colore del pixel in base alle coordinate HSV."""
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


def _raggi_fascia(R, fascia):
    r_min_p, r_max_p = fascia
    return [R * (r_min_p + (r_max_p - r_min_p) * (p + 0.5) / PASSI_INTERNI)
            for p in range(PASSI_INTERNI)]


def hsv_medio_fascia(get_hsv_func, cx, cy, R, fascia):
    """Ritorna (H, S, V) medi della fascia. H e' una media circolare (rosso a cavallo 179->0)."""
    hs, ss, vs = [], [], []
    for r in _raggi_fascia(R, fascia):
        for c, s in TRIG:
            px = get_hsv_func(int(cx + r * c), int(cy + r * s))
            hs.append(int(px[0]))
            ss.append(int(px[1]))
            vs.append(int(px[2]))
    ang = np.array(hs, dtype=np.float32) * (2 * math.pi / 180.0)
    h_med = (math.atan2(np.sin(ang).mean(), np.cos(ang).mean()) % (2 * math.pi)) \
        * 180.0 / (2 * math.pi)
    return float(h_med), float(np.mean(ss)), float(np.mean(vs))


def leggi_anelli_con_medie(get_hsv_func, cx, cy, R):
    """Ritorna (lista colori, lista (H,S,V) medi per anello)."""
    anelli, medie = [], []
    for fascia in FASCE_ANELLI:
        voti = {}
        for r in _raggi_fascia(R, fascia):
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


def leggi_anelli_geometrici(get_hsv_func, cx, cy, R):
    """Come l'originale: ritorna solo la lista dei colori."""
    anelli, _ = leggi_anelli_con_medie(get_hsv_func, cx, cy, R)
    return anelli


def punteggio(anelli):
    """Somma i pesi dei colori degli anelli (colori sconosciuti valgono 0)."""
    return sum(PESI.get(c, 0) for c in anelli)


def verifica_anelli_consecutivi(anelli):
    """Cerca anelli ADIACENTI con lo stesso colore e restituisce i colori coinvolti."""
    consecutivi = []
    for i in range(len(anelli) - 1):
        if anelli[i] == anelli[i + 1] and anelli[i] not in consecutivi:
            consecutivi.append(anelli[i])
    return consecutivi


def trova_target_opencv(img_bgr, img_hsv):
    """Trova il bersaglio circolare. Ritorna (cx, cy, raggio) oppure None."""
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
