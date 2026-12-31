# Progetto G3DCV 2026 – Space carving basato su silhouette
## Indice e panoramica

Questa cartella documenta, file per file, **cosa è stato fatto, perché, e perché sono state scelte certe tecniche invece di altre**.
Serve come materiale di studio per l'orale e come base per il `README` (la sezione sull'uso dell'AI del README va però scritta da te, con parole tue: il testo del progetto la richiede esplicitamente).

### Come leggere le etichette
In tutta la documentazione le affermazioni sono marcate così:

| Etichetta | Significato |
|---|---|
| **[MISURATO]** | c'è un esperimento sui tuoi video con numeri riportati |
| **[VALUTATO]** | scelta motivata a tavolino (teoria/corso), **non** confrontata sperimentalmente |
| **[DA FARE]** | idea non ancora realizzata |

Quando un'alternativa è stata scartata, si dice sempre se la scelta è misurata o solo ragionata. All'orale è la distinzione più onesta e più solida.

---

## 1. L'obiettivo (dal testo del progetto)

Ricostruire la forma 3D di un oggetto appoggiato su un piatto girevole, con la tecnica dello **space carving** (Kutulakos & Seitz, 2000), a partire da un video in cui una camera **calibrata e ferma** inquadra il piatto mentre ruota. Le pose della camera rispetto all'oggetto non sono note: si ricavano da un **marker fiduciale** stampato sul piatto.

Vincoli del testo:
- due programmi distinti: **calibratore** (da video di scacchiera, senza intervento) e **space carving** (da video dell'oggetto, su *tutti* i frame, senza intervento);
- solo **Python 3, NumPy e OpenCV** (niente Open3D, niente matplotlib, niente scipy);
- posa con **due metodi**: fattorizzazione dell'omografia H e `solvePnP` (suggerito IPPE); errore di riproiezione, obiettivo < 1 px;
- uscita: lista di voxel (centri o cubi) in un file **PLY** apribile con MeshLab;
- codice commentato, `README` con l'uso dell'AI, nessun dato nello zip.

## 2. La pipeline

```
calibration.mp4 ──► calibration.py ──► results/calibration.npz   (K, dist)
                                                │
objXX.mp4 ──► remap (undistort con K, dist) ◄───┘
                 │
                 ├──► marker.py     ──► marche rilevate + ID  ──► punti 3D↔2D
                 │                                                    │
                 │                                   pose.py (PnP e H, errore, validazione)
                 │                                                    │
                 │                              results/poses_objXX.npz  (R, t per frame, "valid")
                 │                                                    │
                 └──► silhouette.py ──► maschera per frame ───────────┤
                                                                      ▼
                                          space_carving.py  (griglia di voxel + carving)
                                                                      │
                                        results/carving/carving_objXX_pnp.npz
                                                                      ▼
                       export_ply.py (+ video + pose per i colori)  ──►  *_voxels.ply, *_cubes.ply, *_preview.png
```

| File | Ruolo | Documento |
|---|---|---|
| `calibration.py` | stima K e distorsione dalla scacchiera | `01_calibrazione.md` |
| `marker.py` | rileva le 24 marche, decodifica gli ID, produce corrispondenze 3D↔2D | `02_marker.md` |
| `pose.py` | posa per frame (PnP e H), errore di riproiezione, validazione dei frame | `03_posa.md` |
| `silhouette.py` | maschera dell'oggetto per ogni frame | `04_silhouette.md` |
| `space_carving.py` | griglia di voxel e carving | `05_space_carving.md` |
| `export_ply.py` | PLY con voxel interni, cubi colorati, anteprima | `06_export_ply.md` |
| (trasversale) | errori trovati e come | `07_registro_errori_e_verifiche.md` |
| (trasversale) | tutte le alternative, in una tabella | `08_scelte_e_alternative.md` |

## 3. Convenzioni (da avere sempre in testa)

**Sistema del marker** (millimetri): origine al centro del piatto, asse **X** verso la marca 0, asse **Y** a 90° in senso antiorario visto dall'alto, asse **Z** *uscente dal foglio* (verso la camera e verso l'oggetto). Il testo dice che l'oggetto sta circa 90 mm sopra il marker. Il sistema è destrorso.

**Sistema della camera**: un punto del marker `X` si scrive `X_cam = R·X + t`. I pixel si ottengono con `x ~ K·X_cam`, dividendo per la terza componente. La matrice di proiezione è `P = K [R | t]` (3×4).

**Centro della camera nel sistema del marker**: `C = −Rᵀ·t`. Con il sistema corretto, `C_z > 0` (la camera sta "sopra" il piatto). È il controllo più semplice per accorgersi di un modello capovolto (vedi registro errori).

**Immagine undistorta**: ogni frame passa per `remap` con le mappe di `initUndistortRectifyMap(K, dist, None, K, ...)`. La nuova matrice di camera è la **stessa K**: dopo il remap l'immagine è quella di una camera pinhole ideale con esattamente quella K, quindi **a `solvePnP` e a tutte le proiezioni si passa distorsione nulla** (applicarla due volte la correggerebbe due volte).

**Numerazione dei frame**: da 1 (come `num_frame` in `marker.py`). Gli indici interni di OpenCV partono da 0.

**I video**: tutti 1920×1080, circa 29,97 fps, H.264. Il contenuto è **ruotato di 90°** (il piatto sta a destra) ma il file non ha metadati di rotazione. **Non vanno ruotati**: K è stata stimata su quel raster esatto, e ruotare dopo scambierebbe fx/fy e cx/cy.

| Video | Frame | Oggetto |
|---|---|---|
| `calibration.mp4` | 2419 | scacchiera 9×6 angoli interni (10×7 quadrati) |
| `obj01.mp4` | 842 | peluche tucano |
| `obj02.mp4` | 645 | dinosauro |
| `obj03.mp4` | 491 | pacchetto di cracker (piatto) |
| `obj04.mp4` | 607 | statuina |

## 4. Risultati chiave **[MISURATO]**

**Calibrazione** (45 viste): `fx = 1668,30`, `fy = 1669,56`, `cx = 960,65`, `cy = 527,41`; distorsione `(k1, k2, p1, p2, k3) = (0,1013, 0,0830, 0, 0, −0,6151)`; RMS **0,598 px** (mediana per vista 0,55; massimo 0,89).

**Posa** (tutti i frame, PnP IPPE; H è la fattorizzazione dell'omografia):

| Video | RMS PnP medio / max | RMS H medio / max | Giri | Frame validi |
|---|---|---|---|---|
| obj01 | 1,73 / 2,74 | 2,15 / 3,98 | 2,22 | 842 / 842 |
| obj02 | 1,76 / 2,59 | 2,22 / 3,98 | 1,68 | 645 / 645 |
| obj03 | 1,73 / 2,52 | 2,12 / 3,93 | 1,28 | 491 / 491 |
| obj04 | 1,72 / 2,73 | 2,10 / 4,18 | 1,61 | 607 / 607 |

**Silhouette**: 0 frame sospetti su tutti e quattro i video, IoU tra frame consecutivi medio 0,984–0,994, circa 46 ms a frame.

**Carving** (griglia comune 125×157×85 mm, passo 1 mm, 1.668.125 voxel; posa PnP, tutti i frame):

| Video | Voxel finali | Dimensioni dell'oggetto (circa) |
|---|---|---|
| obj01 | 161.673 | 95 × 91 × 78 mm |
| obj02 | 63.858 | 95 × 57 × 41 mm |
| obj03 | 172.457 | 76 × 133 × 65 mm |
| obj04 | 48.696 | 57 × 57 × 75 mm |

Con le pose di H si ottiene l'1–2% di voxel in meno (`obj01`: 158.737, −1,8%).

## 5. Come si esegue

```bash
python calibration.py                                  # -> results/calibration.npz
python pose.py --video data/obj01.mp4 --all --out results/poses_obj01.npz
python silhouette.py --video data/obj01.mp4 --frame 200      # immagini di debug di un frame
python silhouette.py --video data/obj01.mp4 --all            # statistiche su tutto il video
python space_carving.py --videos data/obj01.mp4 --all        # -> results/carving/carving_obj01_pnp.npz
python export_ply.py --in results/carving/carving_obj01_pnp.npz
```

## 6. Limiti noti e lavoro rimanente

- `space_carving.py` richiede ancora il file delle pose generato da `pose.py --all`: per rispettare il testo ("programma che prende un video e produce i voxel") conviene che calcoli le pose da solo. **[DA FARE]**
- In `space_carving.py` la modalità di ispezione di un frame ignora gli override di `params` da riga di comando, e `--max-misses` è citato nella docstring ma non è implementato. **[DA FARE]**
- L'errore di riproiezione sta a ~1,7 px contro l'obiettivo di 1 px del testo. L'analisi dell'errore (vedi `03_posa.md`) mostra che è per il 69% sistematico: c'è una via (restringere il modello del marker di ~0,1 mm per lato, RMS 1,75 → 1,44 px) non ancora integrata. **[MISURATO, DA FARE]**
- Le soglie della silhouette sono euristiche (fattori 1,5× e 2,5× sul telo); la verifica vera è confrontare il modello finale con le maschere. **[DA FARE]**
- `README` con la sezione sull'uso dell'AI: **da scrivere da te**.
