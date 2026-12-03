# -*- coding: utf-8 -*-
"""Script webcam basato su HSV per massima stabilita' dei colori.

IDEA GENERALE DEL PROGRAMMA
---------------------------
1. Prende i fotogrammi (frame) dalla webcam, uno dopo l'altro.
2. In ogni frame cerca un bersaglio circolare colorato (cerchi concentrici).
3. Se lo trova, "legge" il colore di ciascuno dei 5 anelli.
4. Calcola un punteggio sommando un peso per ogni colore.
5. Disegna tutto sopra l'immagine e la mostra a schermo.
"""

import math
import cv2
import numpy as np

# ---------------- CONFIGURAZIONE ----------------

PESI = {"blu": 2, "verde": 1, "giallo": 0, "rosso": -1, "nero": -2}

R_MIN = 25
N_ANGOLI = 24

# Le fasce vengono ristrette leggermente verso il centro di ciascun anello
# (evitando il 15% piu' interno e piu' esterno di ogni fascia che tocca il bordo adiacente)
FASCE_ANELLI = [
    (0.04, 0.18),  # 1° anello (Centro - rosso)
    (0.23, 0.37),  # 2° anello (rosso)
    (0.43, 0.57),  # 3° anello (giallo)
    (0.63, 0.77),  # 4° anello (nero)
    (0.83, 0.96),  # 5° anello (Esterno - verde)
]

TRIG = [
    (
        math.cos(2 * math.pi * k / N_ANGOLI),
        math.sin(2 * math.pi * k / N_ANGOLI),
    )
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

    # 1. Nero: assorbe luce, quindi v e' basso. Anche con riflessi da lampada,
    # se la luminosita' e' sotto 65 e' categoricamente nero.
    if v < 65:
        return "nero"

    # 2. Sfondo bianco / carta esterna: molto luminoso e privo di colore
    if s < 40 and v > 140:
        return "bianco"

    # 3. Se la saturazione e' bassa (s < 55) ed e' di media luminosita', e' nero
    if s < 55 and v < 110:
        return "nero"

    # 4. Colori saturi:
    if h <= 12 or h >= 165:
        return "rosso"
    elif h <= 38:
        # Il giallo reale del bersaglio ha saturazione e luminosita' elevate
        if v < 85 or s < 60:
            return "nero"
        return "giallo"
    elif h <= 85:
        # Il verde deve essere sufficientemente saturo
        if s < 55 or v < 60:
            return "nero"
        return "verde"
    elif h <= 135:
        if s < 50:
            return "nero"
        return "blu"

    return "nero"


def leggi_anelli_geometrici(get_hsv_func, cx, cy, R):
    """Per ogni anello del bersaglio determina il colore dominante."""
    anelli = []

    for r_min_p, r_max_p in FASCE_ANELLI:
        voti_fascia = {}
        passi_interni = 5

        for p in range(passi_interni):
            r = R * (r_min_p + (r_max_p - r_min_p) * (p + 0.5) / passi_interni)

            for c, s in TRIG:
                x = int(cx + r * c)
                y = int(cy + r * s)
                hsv_val = get_hsv_func(x, y)
                nome = classifica_hsv(hsv_val)
                # Il bianco (sfondo) non fa parte del bersaglio
                if nome and nome != "bianco":
                    voti_fascia[nome] = voti_fascia.get(nome, 0) + 1

        colore_vinto = "nero"
        max_voti = 0
        for nome, voti in voti_fascia.items():
            if voti > max_voti:
                max_voti = voti
                colore_vinto = nome
        anelli.append(colore_vinto)

    return anelli


def punteggio(anelli):
    """Somma i pesi dei colori degli anelli (colori sconosciuti valgono 0)."""
    return sum(PESI.get(c, 0) for c in anelli)


def verifica_anelli_consecutivi(anelli):
    """Cerca anelli ADIACENTI con lo stesso colore e restituisce i colori coinvolti."""
    consecutivi = []
    for i in range(len(anelli) - 1):
        if anelli[i] == anelli[i + 1]:
            if anelli[i] not in consecutivi:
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


def main():
    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("Errore: Impossibile aprire la webcam.")
        return

    print("Webcam HSV avviata. Inquadra il bersaglio. Premi 'q' per uscire.")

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

        if t is not None:
            cx, cy, R = t
            cv2.circle(img_bgr, (int(cx), int(cy)), int(R), (0, 255, 0), 2)
            cv2.circle(img_bgr, (int(cx), int(cy)), 3, (0, 0, 255), -1)

            anelli = leggi_anelli_geometrici(get_hsv, cx, cy, R)
            p_tot = punteggio(anelli)
            ripetuti = verifica_anelli_consecutivi(anelli)

            cv2.putText(
                img_bgr,
                f"Punteggio: {p_tot}",
                (30, 40),
                cv2.FONT_HERSHEY_SIMPLEX,
                1,
                (0, 255, 0),
                2,
            )
            cv2.putText(
                img_bgr,
                f"Anelli: {', '.join(anelli)}",
                (30, 80),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (255, 255, 255),
                2,
            )
            if ripetuti:
                cv2.putText(
                    img_bgr,
                    f"ATTENZIONE: Consecutivi {', '.join(ripetuti)}",
                    (30, 120),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (0, 0, 255),
                    2,
                )
        else:
            cv2.putText(
                img_bgr,
                "Nessun bersaglio trovato",
                (30, 40),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 0, 255),
                2,
            )

        cv2.imshow("Riconoscimento Bersaglio - Webcam HSV", img_bgr)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
