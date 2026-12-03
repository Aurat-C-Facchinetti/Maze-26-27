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

import math          # funzioni matematiche (seno, coseno, pi greco)
import cv2           # OpenCV: la libreria per elaborare immagini e video
import numpy as np   # NumPy: libreria per lavorare con array di numeri.
                     # In OpenCV un'immagine E' un array NumPy.

# ---------------- CONFIGURAZIONE ----------------

# Quanti punti vale ciascun colore. Il punteggio finale e' la somma
# dei pesi dei 5 anelli (es. blu=+2, nero=-2).
PESI = {"blu": 2, "verde": 1, "giallo": 0, "rosso": -1, "nero": -2}

# Raggio minimo (in pixel) perche' un cerchio venga considerato un bersaglio.
# Serve a scartare macchioline piccole che non sono il bersaglio.
R_MIN = 25

# In ogni anello campioniamo il colore lungo 24 direzioni (una ogni 15 gradi),
# come se guardassimo le lancette di un orologio con 24 posizioni.
N_ANGOLI = 24

# Ogni anello e' definito come una "fascia" tra due frazioni del raggio.
# 0.0 = centro del bersaglio, 1.0 = bordo esterno.
# Esempio: (0.20, 0.40) = dal 20% al 40% della distanza centro->bordo.
FASCE_ANELLI = [
    (0.00, 0.20),  # 1° anello (Centro)
    (0.20, 0.40),  # 2° anello
    (0.40, 0.60),  # 3° anello
    (0.60, 0.80),  # 4° anello
    (0.80, 1.00),  # 5° anello (Esterno)
]

# Pre-calcoliamo una volta sola coseno e seno dei 24 angoli.
# Servono per trasformare "distanza + angolo" in coordinate (x, y):
#   x = centro_x + distanza * coseno(angolo)
#   y = centro_y + distanza * seno(angolo)
# Calcolarli qui evita di rifarlo migliaia di volte per ogni frame.
TRIG = [
    (
        math.cos(2 * math.pi * k / N_ANGOLI),  # 2*pi = giro completo (in radianti)
        math.sin(2 * math.pi * k / N_ANGOLI),
    )
    for k in range(N_ANGOLI)
]


def bilancia_bianco(img_bgr):
    """Corregge la dominante di colore (es. camera bluastra): prende i pixel
    piu' chiari (lo sfondo bianco del foglio), calcola la loro media per canale
    e scala B, G, R in modo che diventino grigio neutro."""
    grigio = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    chiari = grigio >= np.percentile(grigio, 70)
    rif = img_bgr[chiari].reshape(-1, 3).astype(np.float32).mean(axis=0)
    guadagno = rif.mean() / np.maximum(rif, 1.0)
    out = img_bgr.astype(np.float32) * guadagno
    return np.clip(out, 0, 255).astype(np.uint8)


def classifica_hsv(hsv):
    """Dato UN pixel HSV (DOPO bilancia_bianco) restituisce il nome del colore."""
    h, s, v = int(hsv[0]), int(hsv[1]), int(hsv[2])

    if v < 42:                       # nero vero (il verde scuro del bersaglio ha V~60)
        return "nero"
    if s < 60 and v > 120:           # sfondo bianco/grigio
        return "bianco"
    if s < 40:                       # grigio scuro/ombra: lo tratto come nero
        return "nero"
    if h <= 12 or h >= 160:
        return "rosso"
    elif h <= 34:
        return "giallo"
    elif h <= 88:
        return "verde"
    elif h <= 135:
        return "blu"
    return "nero"


def leggi_anelli_geometrici(get_hsv_func, cx, cy, R):
    """Per ogni anello del bersaglio determina il colore dominante.

    Parametri:
      get_hsv_func : funzione che dato (x, y) restituisce il pixel HSV
      cx, cy       : coordinate del centro del bersaglio (in pixel)
      R            : raggio del bersaglio (in pixel)

    Metodo: "voto a maggioranza". Si prelevano molti pixel campione
    dentro la fascia dell'anello, si classifica ognuno, vince il colore
    che compare piu' volte. Cosi' un pixel disturbato non rovina il risultato.
    """
    anelli = []  # qui metteremo il colore vincitore di ogni anello

    for r_min_p, r_max_p in FASCE_ANELLI:
        voti_fascia = {}      # dizionario: nome colore -> numero di voti
        passi_interni = 5     # dentro la fascia usiamo 5 distanze diverse

        for p in range(passi_interni):
            # Distanza dal centro del campione, in pixel.
            # Si prende il punto medio di ognuna delle 5 sotto-fasce
            # (da qui il "+ 0.5"), poi si moltiplica per R per passare
            # da frazione del raggio a pixel.
            r = R * (r_min_p + (r_max_p - r_min_p) * (p + 0.5) / passi_interni)

            # Per ogni distanza, guardiamo tutte le 24 direzioni
            for c, s in TRIG:
                # Coordinate del pixel da leggere (devono essere intere)
                x = int(cx + r * c)
                y = int(cy + r * s)
                hsv_val = get_hsv_func(x, y)        # leggo il pixel
                nome = classifica_hsv(hsv_val)      # lo classifico
                # Il bianco (sfondo) non vota: non fa parte degli anelli
                if nome and nome != "bianco":
                    voti_fascia[nome] = voti_fascia.get(nome, 0) + 1

        # Totale campioni per anello: 5 distanze x 24 angoli = 120 voti.
        # Cerchiamo il colore con piu' voti.
        colore_vinto = "nero"   # valore di default se nessuno ha votato
        max_voti = 0
        for nome, voti in voti_fascia.items():
            if voti > max_voti:
                max_voti = voti
                colore_vinto = nome
        anelli.append(colore_vinto)

    return anelli  # lista di 5 colori, dal centro verso l'esterno


def punteggio(anelli):
    """Somma i pesi dei colori degli anelli (colori sconosciuti valgono 0)."""
    return sum(PESI.get(c, 0) for c in anelli)


def verifica_anelli_consecutivi(anelli):
    """Cerca anelli ADIACENTI con lo stesso colore e restituisce i colori
    coinvolti (senza duplicati). Es: [blu, blu, rosso, nero, nero] -> [blu, nero]
    """
    consecutivi = []
    for i in range(len(anelli) - 1):          # confronto ogni anello col successivo
        if anelli[i] == anelli[i + 1]:
            if anelli[i] not in consecutivi:  # evito di scrivere due volte lo stesso colore
                consecutivi.append(anelli[i])
    return consecutivi


def trova_target_opencv(img_bgr, img_hsv):
    """Trova il bersaglio circolare. Ritorna (cx, cy, raggio) oppure None.

    img_bgr / img_hsv devono essere GIA' bilanciati (bilancia_bianco).
    Maschera = tutto cio' che NON e' sfondo (colorato oppure scuro)."""
    sat = img_hsv[:, :, 1]
    val = img_hsv[:, :, 2]
    sfondo = (sat < 60) & (val > 120)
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
        # quanto il contorno riempie il cerchio che lo racchiude (cerchio vero ~0.8-1)
        riempimento = area / (math.pi * radius * radius)
        if circ < 0.5 or riempimento < 0.55:
            continue
        score = area * circ * riempimento
        if score > best_score:
            best_score = score
            migliore = (x, y, radius)
    return migliore


def main():
    # Apro la webcam. 0 = prima webcam del computer (1 = seconda, ecc.)
    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("Errore: Impossibile aprire la webcam.")
        return

    print(
        "Webcam HSV avviata. Inquadra il bersaglio. Premi 'q' per uscire."
    )

    # Ciclo infinito: un giro = un fotogramma elaborato
    while True:
        # Leggo un fotogramma. ret = True se la lettura e' riuscita,
        # img_bgr = l'immagine. OpenCV usa l'ordine colori Blu-Verde-Rosso (BGR).
        ret, img_bgr = cap.read()
        if not ret:
            break  # niente frame: esco dal ciclo

        # Converto l'immagine da BGR a HSV (tutta in una volta)
        img_bgr = bilancia_bianco(img_bgr)
        img_hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
        h, w = img_bgr.shape[:2]  # altezza e larghezza dell'immagine

        # Funzione "di comodo" che legge il pixel HSV in (x, y).
        # Prima limita x e y dentro i bordi dell'immagine, cosi' non si
        # va mai fuori e non si ottiene un errore.
        # Nota: nelle immagini NumPy si indica prima la riga (y), poi la colonna (x).
        def get_hsv(x, y):
            x = max(0, min(w - 1, x))
            y = max(0, min(h - 1, y))
            return img_hsv[y, x]

        # Cerco il bersaglio nel frame corrente
        t = trova_target_opencv(img_bgr, img_hsv)

        if t is not None:
            cx, cy, R = t
            # Cerchio verde attorno al bersaglio (spessore 2)
            # (i colori in OpenCV sono (B, G, R): (0,255,0) = verde)
            cv2.circle(img_bgr, (int(cx), int(cy)), int(R), (0, 255, 0), 2)
            # Pallino rosso pieno (-1 = riempito) nel centro
            cv2.circle(img_bgr, (int(cx), int(cy)), 3, (0, 0, 255), -1)

            # Leggo i colori dei 5 anelli e calcolo punteggio e ripetizioni
            anelli = leggi_anelli_geometrici(get_hsv, cx, cy, R)
            p_tot = punteggio(anelli)
            ripetuti = verifica_anelli_consecutivi(anelli)

            # Scrivo il punteggio sull'immagine
            # putText(immagine, testo, posizione(x,y), font, dimensione, colore, spessore)
            cv2.putText(
                img_bgr,
                f"Punteggio: {p_tot}",
                (30, 40),
                cv2.FONT_HERSHEY_SIMPLEX,
                1,
                (0, 255, 0),
                2,
            )
            # Scrivo l'elenco dei colori degli anelli
            cv2.putText(
                img_bgr,
                f"Anelli: {', '.join(anelli)}",
                (30, 80),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (255, 255, 255),
                2,
            )

            # Se ci sono anelli adiacenti dello stesso colore, avviso in rosso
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
            # Nessun bersaglio trovato: messaggio in rosso
            cv2.putText(
                img_bgr,
                "Nessun bersaglio trovato",
                (30, 40),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 0, 255),
                2,
            )

        # Mostro il frame in una finestra
        cv2.imshow("Riconoscimento Bersaglio - Webcam HSV", img_bgr)
        # waitKey(1) aspetta 1 ms un tasto e permette alla finestra di aggiornarsi.
        # "& 0xFF" isola l'ultimo byte del codice tasto; ord("q") = codice di 'q'.
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    # Pulizia finale: rilascio la webcam e chiudo le finestre
    cap.release()
    cv2.destroyAllWindows()


# Questo blocco fa partire main() solo se il file viene eseguito direttamente
# (e non se viene importato da un altro script).
if __name__ == "__main__":
    main()
