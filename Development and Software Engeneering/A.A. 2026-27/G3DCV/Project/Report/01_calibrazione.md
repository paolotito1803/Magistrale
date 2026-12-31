# 01 – Calibrazione della camera (`calibration.py`)

## 1. A cosa serve e cosa produce

Per passare dai pixel allo spazio 3D bisogna conoscere come è fatta la camera *dentro*. La calibrazione stima due cose che **non cambiano mai** finché non si cambia camera o zoom:

- **K**, la matrice intrinseca:
  ```
        | fx  0  cx |
    K = |  0 fy  cy |        fx, fy = focale in pixel;  (cx, cy) = punto principale
        |  0  0   1 |
  ```
- **dist**, i coefficienti di distorsione della lente `(k1, k2, p1, p2, k3)`.

Servono in tre punti del progetto: per **undistorcere** ogni frame, per `solvePnP` e per la fattorizzazione di H (che usano K), e per costruire `P = K[R|t]` con cui si proiettano i voxel. Si calcola **una volta sola**; il programma di carving la legge da `results/calibration.npz`.

Cosa **non** serve: `rvecs` e `tvecs` (la posa della scacchiera in ogni vista) sono un sottoprodotto; nel progetto le pose si ricavano dal marker.

## 2. La teoria in breve (metodo di Zhang, slide 649–664)

Modello pinhole con distorsione:
```
x_n = X_cam/Z_cam,  y_n = Y_cam/Z_cam                      (coordinate normalizzate)
r² = x_n² + y_n²
x_d = x_n (1 + k1 r² + k2 r⁴ + k3 r⁶) + 2 p1 x_n y_n + p2 (r² + 2 x_n²)
y_d = y_n (1 + k1 r² + k2 r⁴ + k3 r⁶) + p1 (r² + 2 y_n²) + 2 p2 x_n y_n
u = fx x_d + cx,   v = fy y_d + cy
```
I `k` sono la distorsione **radiale** (a botte o a cuscinetto), i `p` quella **tangenziale** (lente non perfettamente parallela al sensore).

La scacchiera è un **piano** con punti 3D noti (X, Y, 0). In ogni vista, l'omografia piano→immagine vale `H = λ K [r1 r2 t]`. Siccome `r1` e `r2` sono ortonormali, ogni vista dà **2 vincoli** su K; con almeno 3 viste in pose diverse K si ricava in forma chiusa. Poi `calibrateCamera` raffina **tutto insieme** (K, distorsione e la posa di ogni vista) minimizzando con Levenberg–Marquardt l'**errore di riproiezione**. Perché servono molte viste in pose diverse: con la scacchiera sempre frontale non si distingue "focale lunga e scacchiera lontana" da "focale corta e scacchiera vicina"; inclinandola e ruotandola si rompe l'ambiguità, e più viste mediano il rumore.

Conteggio: con 45 viste ci sono 45 × 54 × 2 = 4860 equazioni e 4 + 5 + 6·45 = 279 incognite: il sistema è molto sovradeterminato.

## 3. Cosa fa il codice

| Funzione | Compito |
|---|---|
| `make_chessboard_object_points` | griglia 3D (X, Y, 0) degli angoli interni, nello stesso ordine in cui OpenCV li restituisce |
| `collect_chessboard_views` | scorre il video, trova la scacchiera, rifinisce gli angoli, raccoglie le viste |
| `compute_per_view_errors` | RMS di riproiezione per ogni vista con `projectPoints` |
| `save_calibration_check` | immagine "originale con angoli | undistorta" per il controllo visivo |
| `calibrate` | chiama `calibrateCamera`, salva `.npz` e `.json`, stampa il riepilogo |

**Campionamento dei frame.** `step = frame_totali // 45 = 53`: si prova un frame ogni 53, quindi equamente distribuiti nel tempo (il testo lo chiede: *"possibly evenly distributed among the sequence"*). Se le viste valide sono meno di 20 si ripassa il video con passo `step//3` e poi con passo 1. In pratica la prima passata basta: **45 viste valide su 45**.

**Rilevamento.** `findChessboardCorners` con `CALIB_CB_ADAPTIVE_THRESH | NORMALIZE_IMAGE | FAST_CHECK` e pattern `(9, 6)` (angoli **interni**: 10×7 quadrati → 9×6 angoli). Poi `cornerSubPix` (finestra 11×11, criterio 30 iterazioni / 0,001 px): sposta ogni angolo dove il gradiente dell'immagine è ortogonale al vettore verso i punti vicini, portando la precisione a una frazione di pixel.

**Modello di distorsione.** `calibrateCamera(..., flags=CALIB_ZERO_TANGENT_DIST)`: p1 = p2 = 0 (il vettore resta di 5 elementi ma si stimano solo i termini radiali). Vedi la sezione 5.

**Uscite.** `results/calibration.npz` con `K`, `dist`, `error`, `per_view_errors`, `frame_indices`, `width`, `height`, `num_views`, `pattern_size`, `zero_tangent_dist`; più `.json` con gli stessi dati e un'immagine di verifica. `marker.py` legge `width`/`height` e avvisa se la risoluzione del video non coincide.

## 4. Risultati **[MISURATO]**

```
K = [[1668.298,    0.   ,  960.651],
     [   0.   , 1669.564,  527.412],
     [   0.   ,    0.   ,    1.   ]]
dist = [ 0.10135, 0.08302, 0, 0, -0.61505 ]
RMS globale = 0.5979 px   |  per vista: min 0.274, mediana 0.551, max 0.892
```
`fx ≈ fy` (differenza dello 0,08%: pixel quasi quadrati), `(cx, cy)` vicino al centro dell'immagine (960, 540): valori plausibili per un 1920×1080. L'errore per vista è contenuto e senza viste anomale.

Con la versione precedente (39 viste, passo 60): RMS 0,605 e `fx = 1663,3`: la focale cambia di circa lo 0,3% da una selezione di viste all'altra, ed è la variabilità normale di una calibrazione planare.

## 5. Perché **questo** modello di distorsione **[MISURATO]**

Il testo suggerisce 5 parametri. Sui dati del progetto c'è un problema pratico: la scacchiera, per stare **intera** nell'inquadratura, non arriva mai ai bordi dell'immagine. Gli angoli rilevati occupano `x ∈ [241, 1662]`, `y ∈ [68, 1048]` (1°–99° percentile: x 336–1505, y 146–947). I termini che pesano soprattutto in periferia (k3 con `r⁶`, ma anche p1, p2) sono quindi **poco vincolati**: l'errore di riproiezione non cambia, ma il loro valore sì, e con esso l'undistort ai bordi.

Come si è verificato: si calibra **due volte, in modo indipendente**, su metà delle viste (pari e dispari) e si confronta quanto differisce l'immagine corretta su una griglia 9×5 di punti. Risultati sulle 39 viste di prima, divergenza massima tra le due calibrazioni:

| Variante | RMS calibrazione | RMS marker | Divergenza: zona oggetto / zona marker / bordi |
|---|---|---|---|
| **p1 = p2 = 0, k3 libero (scelta)** | 0,605 | 1,74 px | **0,5 / 3,6 / 8,3 px** |
| 5 parametri liberi | 0,603 | 1,70 px | 1,1 / 8,5 / 22,0 px |
| k3 fisso, p1 e p2 liberi | 0,603 | 1,69 px | 1,2 / 8,1 / 19,6 px |
| p1 = p2 = 0 e k3 fisso | 0,605 | 1,82 px | 0,5 / 3,9 / 10,3 px |

Lettura: l'errore (di calibrazione e sul marker) è praticamente **identico** in tutte le varianti; cambia la **stabilità**. Fissare p1 e p2 la migliora molto, specie nella zona dell'oggetto (0,5 px) e del marker. Con una selezione di viste diversa (40 viste a passo 4) il caso peggiore era ancora più netto: con 5 parametri liberi k3 valeva −1,55 e −0,80 nelle due metà e l'undistort divergeva di **centinaia di pixel** ai bordi (a parità di RMS, 0,488 px); con k3 fisso la divergenza scendeva a 6–15 px agli angoli e circa 1 px al centro.

Un dettaglio onesto: **k3 stesso varia da una selezione all'altra** (−0,12 con 39 viste, −0,62 con 45 viste). Non è un problema perché i tre termini radiali sono fortemente correlati (producono una distorsione complessiva simile nella zona vista), e l'errore sul marker resta uguale (1,76 px). Il vettore resta di 5 elementi `(k1, k2, 0, 0, k3)`, quindi rispetta il testo ("5-parameter model").

Una correzione di rotta da ricordare: in un primo momento era stato consigliato di fissare k3; i dati hanno mostrato che la scelta migliore è fissare **p1 e p2** (questa è la configurazione finale). Vedi il registro errori.

## 6. Altre scelte e perché

- **Dimensione del quadretto = 1,0 (unità arbitraria).** K, distorsione e errore in pixel sono *invarianti* rispetto alla scala; la scala influisce solo su `tvecs`, che non usiamo. Non serve misurare il foglio. **[VALUTATO, verificato dalla teoria]**
- **Nessun filtro sulla nitidezza dei frame.** Con la selezione dei frame più nitidi (varianza del Laplaciano sopra la mediana) l'RMS scende da 0,61 a 0,50 px, ma soglie più severe (1,3× la mediana) fanno **spostare K** (fx 1669 → 1715, +2,7%): si selezionano pose "di parte" (la nitidezza dipende dalla posa). Con una selezione uniforme nel tempo K è più affidabile, anche se l'RMS è un po' più alto. **[MISURATO]**
- **Non ruotare i frame.** I video hanno il contenuto ruotato di 90° ma K vale per quel raster; ruotare *dopo* la calibrazione scambierebbe fx/fy e cx/cy. Calibrazione e video `obj` si trattano allo stesso modo. **[VALUTATO]**
- **`CALIB_CB_FAST_CHECK`.** Accelera il rifiuto dei frame senza scacchiera; in questo video non ha fatto perdere nessuna vista (45/45). **[MISURATO]**
- **K in `float64`.** Con `float32` si perde precisione e i numeri non coincidono più con i riferimenti.

## 7. Alternative considerate

| Alternativa | Stato | Perché non usata |
|---|---|---|
| `findChessboardCornersSB` (rilevatore a "sector based") | **[VALUTATO]** | più robusto in condizioni difficili, ma il rilevatore classico trova la scacchiera in 300/303 frame provati: nessun bisogno; il classico è quello del corso e del tutorial citato dal testo |
| ChArUco / cerchi asimmetrici | **[VALUTATO]** | si userebbe se la scacchiera fosse spesso parzialmente occlusa; qui è sempre intera |
| Modello razionale (`CALIB_RATIONAL_MODEL`, 8 coeff.) | **[VALUTATO]** | più parametri su dati che già non vincolano i 5: peggiorerebbe la stabilità |
| Modello fisheye | **[VALUTATO]** | la lente è a campo normale, distorsione a botte moderata (k1 ≈ 0,10) |
| Autocalibrazione dal marker stesso | **[VALUTATO]** | il marker è planare e visto sempre da una posa quasi identica (camera ferma): vincolerebbe male K |
| 5 parametri tutti liberi | **[MISURATO]** | stesso errore ma molto meno stabile (tabella sopra) |
| Fissare solo k3 | **[MISURATO]** | stabilità peggiore di fissare p1 e p2 |

## 8. Limiti

- La scacchiera non arriva ai bordi: la correzione di distorsione **ai bordi dell'immagine è un'estrapolazione**. Il marker e l'oggetto stanno nella zona ben coperta, quindi non è un problema per questo progetto.
- Dopo l'undistort restano bande nere (circa 19 px ai lati, 5–9 px sopra e sotto) perché la nuova matrice è K. Chi calcola statistiche di colore sull'immagine undistorta le deve evitare (vedi `04_silhouette.md`).

## 9. Domande tipiche all'orale

- *Perché servono molte viste in pose diverse?* Per rompere l'ambiguità distanza/focale e mediare il rumore; ogni vista dà 2 vincoli su K.
- *Cosa minimizza `calibrateCamera`?* La somma dei quadrati degli errori di riproiezione su tutte le viste, rispetto a K, distorsione e pose.
- *Perché p1 = p2 = 0?* Dati non vincolano i termini periferici; stesso errore, calibrazione molto più stabile (tabella, misurata).
- *Che significa RMS 0,6 px?* Che riproiettando i punti noti con i parametri stimati si cade in media a poco più di mezzo pixel da dove la camera li ha visti.
- *Cosa succederebbe con una K sbagliata?* Le pose (PnP, H) sarebbero sistematicamente sbagliate e il carving taglierebbe nel posto sbagliato.
