# -*- coding: utf-8 -*-
"""GestoreVittime: ricerca, riconoscimento e comunicazione con le telecamere.

MODALITA' IN MOVIMENTO (default): le camere restano accese mentre il robot avanza,
cosi' vedono tutto il muro anche se l'inquadratura ne copre solo un pezzo.
Ogni rilevamento ha l'orario in cui e' arrivato; quando il robot ha finito il passo e
conosce i muri della nuova cella, il gestore ricostruisce DOVE si trovava il robot in
quel momento e registra la vittima sul muro giusto (cella di partenza o di arrivo).

Regola di registrazione (per ogni muro = piano, cella, direzione assoluta):
  - se la mappa dice che non c'e' muro su quel lato -> il rilevamento e' scartato
  - se su quel muro c'e' gia' una vittima              -> scartato
  - altrimenti                                          -> vittima registrata

Hook da chiamare nel robot (vedi documentazione):
  inizia_movimento()   subito prima di mandare il comando di avanzamento
  fine_movimento(ok)   appena il movimento e' confermato (o fallito)
  pausa()              prima di ruotare / a fine percorso
  aggiorna()           a robot fermo, DOPO la lettura dei muri della cella
"""
import os
import threading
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
DURATA_SCANSIONE = getattr(S, "VITTIME_DURATA_SCANSIONE", 1.0)    # solo scansione da fermo
SALVA_FRAME = getattr(S, "VITTIME_SALVA_FRAME", True)
DIR_FRAME = getattr(S, "VITTIME_DIR_FRAME", "vittime_frames")
SOLO_SE_MURO = getattr(S, "VITTIME_SOLO_SE_MURO", True)           # accetta solo lati con un muro
MIN_COLORI_DISTINTI = getattr(S, "VITTIME_MIN_COLORI", 2)         # un bersaglio ha >= 2 colori negli anelli
IN_MOVIMENTO = getattr(S, "VITTIME_IN_MOVIMENTO", True)           # camere accese durante il passo
SCANSIONE_FERMO = getattr(S, "VITTIME_SCANSIONE_FERMO", False)   # in piu', una sosta a ogni cella
LATENZA_CAMERA = getattr(S, "VITTIME_LATENZA_CAMERA", 0.4)        # s tra avvistamento e messaggio
SOGLIA_CELLA = getattr(S, "VITTIME_SOGLIA_CELLA", 0.5)            # 0..1: oltre questa frazione del passo = cella di arrivo
UNISCI_S = getattr(S, "VITTIME_UNISCI_S", 1.0)                    # rilevamenti uguali entro questi s = lo stesso


class GestoreVittime:
    def __init__(self, world, on_vittima=None, log=print):
        self.world = world
        self.on_vittima = on_vittima
        self.log = log
        self.camere = []
        self.vittime = []            # elenco completo delle vittime trovate (dict, con piano)
        self.attivo = False
        self._cv2 = self._np = self._T = None

        self._lock = threading.RLock()
        self._candidati = []         # rilevamenti non ancora attribuiti a un muro
        self._accese = set()         # camere con riconoscimento attivo
        self._mov = []               # passi completati: {t0, t1, piano, a, b, gradi, ok}
        self._corrente = None        # passo in corso
        self._ref = None             # (t, piano, x, y, gradi) quando si accendono le camere da fermo
        self._stop = threading.Event()
        self._thread = None

        self._carica_visione()
        self._apri_camere()
        if self.attivo:
            self._thread = threading.Thread(target=self._loop_eventi, daemon=True)
            self._thread.start()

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
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        for c in self.camere:
            try:
                c.chiudi()
            except Exception:
                pass
        self.attivo = False

    # ------------------------------------------------------ stato del robot
    def _stato(self):
        r = self.world.robot
        return self.world.current_floor, r.coordinata.x, r.coordinata.y, r.gradi

    @staticmethod
    def _dir_assoluta(gradi, lato):
        """0 = nord, 1 = est, 2 = sud, 3 = ovest (come i bit di Mappa.walls)."""
        return (Mappa.dir_index_from_deg(gradi) + LATI[lato]) % 4

    def _muro_presente(self, piano, cella, d):
        m = self.world.piani[piano]
        x, y = cella
        if not (0 <= x < m.w and 0 <= y < m.h):
            return False
        return (int(m.walls[y, x]) & Mappa.bit_for_dir(d)) != 0

    def _vittima_su_muro(self, piano, cella, d):
        x, y = cella
        return any((v["piano"], v["x"], v["y"], v["dir"]) == (piano, x, y, d) for v in self.vittime)

    # -------------------------------------------------- accendi / spegni camere
    def _accendi(self, camere):
        nuove = []
        with self._lock:
            if not self._accese:
                piano, x, y, g = self._stato()
                self._ref = (time.time(), piano, x, y, g)
            for c in camere:
                if c.connessa and c not in self._accese:
                    c.svuota()
                    c.start()
                    self._accese.add(c)
                    nuove.append(c)
        return nuove

    def _spegni(self, camere=None):
        with self._lock:
            for c in list(self._accese if camere is None else camere):
                if c in self._accese:
                    c.stop()
                    self._accese.discard(c)

    # ------------------------------------------------------ hook di movimento
    def inizia_movimento(self):
        """Da chiamare subito prima di mandare il comando di avanzamento."""
        if not self.attivo or not IN_MOVIMENTO:
            return
        piano, x, y, g = self._stato()
        with self._lock:
            self._corrente = {"t0": time.time(), "piano": piano, "a": (x, y), "gradi": g}
        self._accendi(self.camere)

    def fine_movimento(self, ok):
        """Da chiamare appena il movimento e' confermato (ok=True) o fallito (ok=False).
        Le coordinate del robot devono essere gia' aggiornate."""
        if not self.attivo or not IN_MOVIMENTO:
            return
        with self._lock:
            s = self._corrente
            if s is None:
                return
            _, x, y, _ = self._stato()
            s["t1"] = time.time()
            s["ok"] = bool(ok)
            s["b"] = (x, y) if ok else None
            self._mov.append(s)
            self._corrente = None
            limite = time.time() - 120.0
            self._mov = [m for m in self._mov if m["t1"] >= limite]

    def pausa(self, scarta=False):
        """Spegne le camere (prima di ruotare, a fine percorso, dopo un LoP).
        scarta=True butta anche i rilevamenti non ancora attribuiti e la cronologia."""
        if not self.attivo:
            return
        self._spegni()
        with self._lock:
            self._corrente = None
            if scarta:
                self._candidati = []
                self._mov = []
                self._ref = None

    # ------------------------------------------------------ thread: raccolta eventi
    def _loop_eventi(self):
        while not self._stop.is_set():
            lavorato = False
            for c in list(self.camere):
                ev = c.prossimo(timeout=0.005)
                if ev is None:
                    continue
                lavorato = True
                with self._lock:
                    accesa = c in self._accese
                if not accesa:
                    continue                          # messaggio arrivato dopo lo STOP: ignoro
                try:
                    self._elabora_evento(c, ev)
                except Exception as e:
                    self.log("[vittime] errore elaborando un messaggio: %s" % e)
            if not lavorato:
                time.sleep(0.005)

    def _elabora_evento(self, cam, ev):
        if ev.tipo == T_RESULT:
            nome = ev.payload.decode(errors="replace")
            if nome in FACCINE:
                with self._lock:
                    self._candidati.append({"t": ev.t, "lato": cam.lato, "tipo": nome,
                                            "origine": "faccina"})
        elif ev.tipo == T_FRAME:
            r = self.analizza_frame(ev.payload)
            piano, x, y, _ = self._stato()
            self._salva_frame(ev.payload, cam.lato, piano, x, y, r)
            if r and r.get("target"):
                with self._lock:
                    self._candidati.append({"t": ev.t, "lato": cam.lato, "tipo": "TARGET",
                                            "origine": "bersaglio", "dettagli": r})

    # ------------------------------------------------ dove era il robot a un dato istante
    def _posizione_a(self, te):
        """(piano, cella, gradi) del robot all'istante te (None se sconosciuta)."""
        with self._lock:
            for s in reversed(self._mov):
                if s["t0"] <= te <= s["t1"]:
                    if not s["ok"] or s["b"] is None:
                        return s["piano"], s["a"], s["gradi"]
                    frac = (te - s["t0"]) / max(s["t1"] - s["t0"], 1e-3)
                    return s["piano"], (s["a"] if frac < SOGLIA_CELLA else s["b"]), s["gradi"]
            ultimo = None
            for s in self._mov:
                if s["t1"] <= te and (ultimo is None or s["t1"] > ultimo["t1"]):
                    ultimo = s
            ref = self._ref
            if ultimo is not None and (ref is None or ultimo["t1"] >= ref[0]):
                cella = ultimo["b"] if (ultimo["ok"] and ultimo["b"]) else ultimo["a"]
                return ultimo["piano"], cella, ultimo["gradi"]
            if ref is not None and te >= ref[0] - 0.05:
                return ref[1], (ref[2], ref[3]), ref[4]
            if ref is not None:
                return ref[1], (ref[2], ref[3]), ref[4]
        return None

    # ------------------------------------------------ attribuzione ai muri
    def _unisci(self, cand):
        """Rilevamenti uguali (stessa camera, stesso tipo) ravvicinati = una sola vittima."""
        gruppi = []
        for c in sorted(cand, key=lambda c: c["t"]):
            for g in gruppi:
                if (g[0]["lato"], g[0]["tipo"]) == (c["lato"], c["tipo"]) and c["t"] - g[-1]["t"] <= UNISCI_S:
                    g.append(c)
                    break
            else:
                gruppi.append([c])
        out = []
        for g in gruppi:
            m = dict(g[len(g) // 2])
            m["t"] = sum(x["t"] for x in g) / len(g)       # istante medio dell'avvistamento
            out.append(m)
        return out

    def risolvi(self, forza=False):
        """Attribuisce i rilevamenti accumulati ai muri e registra le vittime nuove.
        Da chiamare a robot fermo, DOPO la lettura dei muri della cella corrente."""
        if not self.attivo:
            return []
        with self._lock:
            cand, self._candidati = self._candidati, []
        nuove = []
        for c in self._unisci(cand):
            pos = self._posizione_a(c["t"] - LATENZA_CAMERA)
            if pos is None:
                continue
            piano, cella, gradi = pos
            d = self._dir_assoluta(gradi, c["lato"])
            if self._vittima_su_muro(piano, cella, d):
                continue                               # vittima gia' trovata su questo muro
            if SOLO_SE_MURO and not forza and not self._muro_presente(piano, cella, d):
                continue                               # nessun muro su quel lato: falso allarme
            esito = {"tipo": c["tipo"], "origine": c["origine"], "dettagli": c.get("dettagli")}
            v = self._registra(piano, cella, c["lato"], d, esito)
            if v is not None:
                nuove.append(v)
        return nuove

    # ------------------------------------------------ ricerca da fermo
    def _da_scansionare(self, cam):
        if not cam.connessa:
            return False
        piano, x, y, g = self._stato()
        d = self._dir_assoluta(g, cam.lato)
        if SOLO_SE_MURO and not self._muro_presente(piano, (x, y), d):
            return False
        if self._vittima_su_muro(piano, (x, y), d):
            return False
        return True

    def scansiona_cella(self, forza=False):
        """Sosta da fermo: accende per al massimo DURATA_SCANSIONE le camere dei muri senza
        vittima della cella corrente. Con forza=True ignora muri e vittime gia' trovate."""
        if not self.attivo:
            return []
        nuove = self.risolvi()                       # prima chiudo quelli del movimento
        camere = [c for c in self.camere if (forza and c.connessa) or self._da_scansionare(c)]
        if not camere:
            return nuove
        t0 = time.time()
        accese_ora = self._accendi(camere)
        fine = t0 + DURATA_SCANSIONE
        while time.time() < fine:
            with self._lock:
                fatto = all(any(k["lato"] == c.lato and k["t"] >= t0 for k in self._candidati)
                            for c in camere)
            if fatto:
                break
            time.sleep(0.02)
        self._spegni(accese_ora)                     # spengo solo quelle accese da questa sosta
        return nuove + self.risolvi(forza=forza)

    def aggiorna(self, forza=False):
        """Punto di ingresso per World: da chiamare a robot fermo, dopo la lettura dei muri."""
        if not self.attivo:
            return []
        if forza:
            return self.scansiona_cella(forza=True)
        nuove = self.risolvi()
        if SCANSIONE_FERMO or not IN_MOVIMENTO:
            nuove += self.scansiona_cella()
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
    def _registra(self, piano, cella, lato, direzione, esito):
        x, y = cella
        if self._vittima_su_muro(piano, cella, direzione):
            return None
        v = {"piano": piano, "x": x, "y": y, "lato": lato, "dir": direzione,
             "tipo": esito["tipo"], "origine": esito["origine"],
             "dettagli": esito.get("dettagli"), "t": time.time()}
        self.vittime.append(v)
        self._registra_in_world(piano, x, y, esito["tipo"], lato)
        if self.on_vittima is not None:
            try:
                self.on_vittima(v)
            except Exception as e:
                self.log("[vittime] errore nel callback on_vittima: %s" % e)
        return v

    def _registra_in_world(self, piano, x, y, tipo, lato):
        """World.registra_vittima scrive sul piano corrente: lo uso solo se coincide."""
        if piano == self.world.current_floor:
            self.world.registra_vittima(x, y, tipo, lato)
        else:
            self.world.vittime.setdefault(piano, {})[(x, y)] = {"type": tipo, "side": lato}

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
