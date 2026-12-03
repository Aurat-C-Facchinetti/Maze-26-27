# -*- coding: utf-8 -*-
"""GestoreVittime: ricerca, riconoscimento e comunicazione con le telecamere.

Si appoggia a World (posizione, mappa, registra_vittima) e a CameraOpenMV (USB).
    world.gestore_vittime = GestoreVittime(world, on_vittima=callback)
    ...dopo ogni movimento riuscito, a robot fermo:
    world.gestore_vittime.scansiona_cella()
"""
import os
import time
from datetime import datetime

import Settings as S
from Mappa import Mappa
from CameraOpenMV import CameraOpenMV, T_RESULT, T_FRAME

# Offset del lato rispetto alla direzione del robot: stessi indici di World.get_walls
LATI = {"fronte": 0, "destra": 1, "retro": 2, "sinistra": 3}
FACCINE = ("FELICE", "TRISTE", "NEUTRA")

# Parametri (definiti in Settings.py)
CAMERE = getattr(S, "CAMERE", [("fronte", None)])                  # [(lato, porta o None), ...]
DURATA_SCANSIONE = getattr(S, "VITTIME_DURATA_SCANSIONE", 1.0)    # secondi massimi per cella/lato
SALVA_FRAME = getattr(S, "VITTIME_SALVA_FRAME", True)
DIR_FRAME = getattr(S, "VITTIME_DIR_FRAME", "vittime_frames")
SOLO_SE_MURO = getattr(S, "VITTIME_SOLO_SE_MURO", True)           # guarda solo i lati con un muro
MIN_COLORI_DISTINTI = getattr(S, "VITTIME_MIN_COLORI", 2)         # un bersaglio ha >= 2 colori negli anelli


class GestoreVittime:
    def __init__(self, world, on_vittima=None, log=print):
        self.world = world
        self.on_vittima = on_vittima
        self.log = log
        self.camere = []
        self.vittime = []            # elenco completo delle vittime trovate (dict)
        self.scansionati = set()     # (piano, x, y, direzione assoluta) gia' controllati
        self.attivo = False
        self._cv2 = self._np = self._T = None

        self._carica_visione()
        self._apri_camere()

    # ---------------------------------------------------------- avvio
    def _carica_visione(self):
        try:
            import cv2
            import numpy as np
            import targets_opencv
            self._cv2, self._np, self._T = cv2, np, targets_opencv
        except Exception as e:
            self.log("[vittime] analisi frame/bersagli NON disponibile (%s): "
                     "restano solo le faccine riconosciute dalla camera" % e)

    def _apri_camere(self):
        libere = CameraOpenMV.porte_openmv()
        for lato, porta in CAMERE:
            if lato not in LATI:
                self.log("[vittime] lato sconosciuto '%s' (usa fronte/destra/retro/sinistra)" % lato)
                continue
            if porta is None:                      # porta non indicata: prendo la prima libera
                usate = [c.porta for c in self.camere]
                porta = next((p for p in libere if p not in usate), None)
            cam = CameraOpenMV(lato, porta, log=self.log)
            try:
                cam.apri()
                cam.stop()                         # parte ferma: la attivo io quando serve
                self.camere.append(cam)
                self.log("[vittime] camera %s collegata su %s" % (lato, porta))
            except Exception as e:
                self.log("[vittime] camera %s NON collegata (%s)" % (lato, e))
        self.attivo = len(self.camere) > 0
        if not self.attivo:
            self.log("[vittime] nessuna camera: il gestore e' disattivato, il robot va avanti senza vittime")

    def chiudi(self):
        for c in self.camere:
            try:
                c.chiudi()
            except Exception:
                pass
        self.attivo = False

    # ------------------------------------------------------ logica di ricerca
    def _dir_assoluta(self, lato):
        return (Mappa.dir_index_from_deg(self.world.robot.gradi) + LATI[lato]) % 4

    def _muro_presente(self, lato):
        m = self.world.current_map()
        rx, ry = self.world.robot.coordinata.x, self.world.robot.coordinata.y
        return (int(m.walls[ry, rx]) & Mappa.bit_for_dir(self._dir_assoluta(lato))) != 0

    def _chiave(self, cam):
        rx, ry = self.world.robot.coordinata.x, self.world.robot.coordinata.y
        return (self.world.current_floor, rx, ry, self._dir_assoluta(cam.lato))

    def _da_scansionare(self, cam):
        if not cam.connessa:
            return False
        if self._chiave(cam) in self.scansionati:
            return False
        if SOLO_SE_MURO and not self._muro_presente(cam.lato):
            return False
        return True

    def scansiona_cella(self, forza=False):
        """Controlla le camere dei lati con un muro nella cella corrente.
        Il robot deve essere FERMO. Con forza=True ignora muri e controlli gia' fatti.
        Ritorna la lista delle nuove vittime trovate."""
        if not self.attivo:
            return []
        camere = [c for c in self.camere if (forza and c.connessa) or self._da_scansionare(c)]
        if not camere:
            return []

        rx, ry = self.world.robot.coordinata.x, self.world.robot.coordinata.y
        piano = self.world.current_floor
        chiavi = {c: self._chiave(c) for c in camere}

        for c in camere:
            c.svuota()
            c.start()

        esito = {c: None for c in camere}       # None = ancora in attesa
        fine = time.time() + DURATA_SCANSIONE
        while time.time() < fine and any(v is None for v in esito.values()):
            for c in camere:
                if esito[c] is not None:
                    continue
                ev = c.prossimo(timeout=0.02)
                if ev is None:
                    continue
                if ev.tipo == T_RESULT:
                    nome = ev.payload.decode(errors="replace")
                    if nome in FACCINE:
                        esito[c] = {"tipo": nome, "origine": "faccina"}
                elif ev.tipo == T_FRAME:
                    r = self.analizza_frame(ev.payload)
                    self._salva_frame(ev.payload, c.lato, piano, rx, ry, r)
                    if r and r.get("target"):
                        esito[c] = {"tipo": "TARGET", "origine": "bersaglio", "dettagli": r}

        for c in camere:
            c.stop()
            self.scansionati.add(chiavi[c])

        nuove = []
        for c in camere:
            if esito[c] is not None:
                v = self._registra(piano, rx, ry, c.lato, esito[c])
                if v is not None:
                    nuove.append(v)
        return nuove

    # ------------------------------------------------------ riconoscimento
    def analizza_frame(self, payload):
        """Frame JPEG a colori -> {'target': bool, 'anelli': [...], 'punteggio': int, ...}."""
        if self._cv2 is None:
            return None
        cv2, np, T = self._cv2, self._np, self._T
        img = cv2.imdecode(np.frombuffer(payload, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return None
        img = T.bilancia_bianco(img)
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        h, w = img.shape[:2]

        def get_hsv(x, y):
            return hsv[max(0, min(h - 1, y)), max(0, min(w - 1, x))]

        t = T.trova_target_opencv(img, hsv)
        if t is None:
            return {"target": False}
        cx, cy, R = t
        anelli = T.leggi_anelli_geometrici(get_hsv, cx, cy, R)
        return {
            "target": len(set(anelli)) >= MIN_COLORI_DISTINTI,
            "anelli": anelli,
            "punteggio": T.punteggio(anelli),
            "ripetuti": T.verifica_anelli_consecutivi(anelli),
            "centro": (round(cx), round(cy)),
            "raggio": round(R),
        }

    # ------------------------------------------------------- registrazione
    def _registra(self, piano, x, y, lato, esito):
        # niente duplicati: stessa vittima, stessa cella, stesso lato
        for v in self.vittime:
            if (v["piano"], v["x"], v["y"], v["lato"], v["tipo"]) == (piano, x, y, lato, esito["tipo"]):
                return None
        v = {"piano": piano, "x": x, "y": y, "lato": lato, "tipo": esito["tipo"],
             "origine": esito["origine"], "dettagli": esito.get("dettagli"), "t": time.time()}
        self.vittime.append(v)
        self.world.registra_vittima(x, y, esito["tipo"], lato)
        if self.on_vittima is not None:
            try:
                self.on_vittima(v)
            except Exception as e:
                self.log("[vittime] errore nel callback on_vittima: %s" % e)
        return v

    def _salva_frame(self, payload, lato, piano, x, y, r):
        if not SALVA_FRAME:
            return
        try:
            os.makedirs(DIR_FRAME, exist_ok=True)
            esito = "target" if (r and r.get("target")) else "no"
            nome = "%s_p%d_x%d_y%d_%s_%s.jpg" % (
                datetime.now().strftime("%H%M%S_%f"), piano, x, y, lato, esito)
            with open(os.path.join(DIR_FRAME, nome), "wb") as f:
                f.write(payload)
        except OSError:
            pass
