# 06 – Esportazione in PLY (`export_ply.py`)

## 1. Cosa chiede il testo e cosa produce il programma

Il testo chiede *"la lista dei voxel contenuti nel volume interno dell'oggetto ricostruito"*, espressa come **punti nel centro di ogni voxel** oppure come **geometria esplicita dei cubi**, in un **PLY** apribile con MeshLab.

`export_ply.py` scrive, a partire dal `.npz` del carving:

| File | Contenuto | A cosa serve |
|---|---|---|
| `<base>_voxels.ply` | **tutti** i voxel occupati, come punti nei centri (colore sulla superficie, grigio all'interno) | è "la lista dei voxel del volume interno" del testo |
| `<base>_cubes.ply` | la superficie come **cubi pieni**: ogni faccia quadrata esposta di un voxel è un quadrilatero colorato | visualizzazione solida a "mattoncini", come la rappresentazione del professore |
| `<base>_surface.ply` | solo i centri dei voxel di superficie (con `--surface-points`) | file leggero; è il comportamento della versione iniziale |
| `<base>_preview.png` | anteprima con 4 punti di vista, disegnata con OpenCV | controllo immediato senza aprire MeshLab; utile anche per l'orale |

## 2. Perché la versione iniziale sembrava diversa dal professore

La versione iniziale esportava **solo i voxel di superficie** (17.112 su 161.673 per `obj01`, il 10,6%), come **nuvola di punti senza colore**. Il carving era già giusto (i numeri coincidono con i riferimenti e il modello si riconosce da ogni lato). Le differenze erano di **rappresentazione**:

1. **Punti contro cubi.** Una nuvola di punti in MeshLab non forma una superficie: si vedono punti sparsi e la superficie sembra "bucherellata". Le facce quadrate danno una superficie solida.
2. **Colore.** Il modello del professore è colorato.
3. **Volume contro superficie.** Il testo chiede i voxel nel volume interno, non solo la buccia.
4. **Punto di vista.** MeshLab apre il modello in una posa arbitraria, e uno stesso tucano visto dall'alto o in obliquo non si riconosce al volo.

## 3. La mesh a cubi (`build_cube_mesh`)

- **Voxel di superficie**: voxel pieno con almeno uno dei 6 vicini (±X, ±Y, ±Z) vuoto.
- **Facce esposte**: per ognuna delle 6 direzioni si prendono i voxel pieni il cui vicino in quella direzione è vuoto (con un bordo di padding, così il bordo della griglia conta come vuoto). Ogni faccia è un quadrato di lato pari al passo, centrato a mezzo passo dal centro del voxel nella direzione della normale.
- **Ordine dei vertici**: antiorario visto da fuori (per la normale `n` lungo l'asse `a`, si prendono le due direzioni tangenti `t1`, `t2` in modo che `t1 × t2 = n`): così le normali delle facce puntano verso l'esterno.
- **Vertici non condivisi**: ogni faccia ha 4 vertici propri, tutti del colore della faccia. In questo modo ogni faccia ha il **suo** colore (con vertici condivisi i colori si mescolerebbero sui bordi e si perderebbe l'aspetto a cubi).

Numeri **[MISURATO]**:

| Video | Voxel pieni | Voxel di superficie | Facce esposte | Vertici |
|---|---|---|---|---|
| obj01 | 161.673 | 17.112 (10,6%) | 29.252 | 117.008 |
| obj02 | 63.858 | 10.201 (16,0%) | 16.770 | 67.080 |
| obj03 | 172.457 | 21.816 (12,7%) | 35.442 | 141.768 |
| obj04 | 48.696 | 9.238 (19,0%) | 14.774 | 59.096 |

## 4. Il colore: campionare dai frame, solo se il voxel si vede

Per ogni voxel di superficie si campiona il colore da **1 frame ogni 10** (85 frame su `obj01`, 65/50/61 sugli altri), e si tiene il campione **solo se**:

1. **il voxel è visibile** (test con z-buffer). Senza questo test un voxel dietro a un altro prenderebbe il colore di quello davanti;
2. **la faccia guarda verso la camera**: il coseno tra la normale della faccia e la direzione voxel→camera è > 0,25 (< ~75°);
3. **il pixel non è telo**: il punteggio della silhouette è > 1 (altrimenti si prenderebbe il blu dello sfondo sui bordi).

Poi si prende la **mediana** dei campioni per canale.

**Dettagli.**
- **Z-buffer.** Si proiettano i centri dei voxel di superficie e si scrive in un'immagine la profondità minima per pixel (`np.minimum.at`). Un voxel misura circa 5 px, quindi un voxel "dietro" non cadrebbe sullo stesso pixel del voxel davanti: si allarga il buffer con un **filtro minimo** (erosione float) di lato pari all'impronta del voxel in pixel (`fx · passo / profondità mediana ≈ 5`, dispari). Visibile se `profondità ≤ z-buffer + 2 mm`.
- **Campione.** Si legge l'immagine sfocata con una media 5×5 (simile all'impronta del voxel) nel pixel di proiezione del **centro** del voxel: il centro sta dentro il visual hull, un po' più vicino all'oggetto vero della faccia esterna.
- **Mediana e non media.** Nei frame dove un voxel sta sul bordo della silhouette, il pixel può cadere sul telo; pochi campioni sbagliati non spostano la mediana.
- **Catena di ripiego** se una faccia non ha campioni propri: campioni validi della faccia → altri campioni visibili della faccia → **colore del suo voxel** → grigio.

Perché serve la catena **[MISURATO]**: la camera sta quasi all'altezza dell'oggetto (centro camera a Z ≈ 139 mm, oggetto tra 88 e 166 mm), quindi **non vede mai le facce rivolte verso l'alto e verso il basso**: tutte le facce ±X e ±Y hanno colore (0,0–0,4% senza campioni), tutte le facce ±Z no (100% senza campioni). Quelle prendono il colore del loro voxel, campionato dalle viste laterali: è anche quello che fa una rappresentazione "a cubi colorati" con un colore per voxel.

| Video | Facce con campioni propri validi | col colore del voxel | grigie |
|---|---|---|---|
| obj01 | 60,2% | 39,8% | 0% |
| obj02 | 54,4% | 45,5% (+0,1% altri campioni) | 0% |
| obj03 | 67,8% | 32,1% (+0,1% altri campioni) | 0% |
| obj04 | 63,5% | 36,5% | 0% |

Il voxel interno (invisibile) è grigio (128, 128, 128).

## 5. Formato PLY scritto

PLY **ASCII**. Header con `element vertex N` e proprietà `x y z` (float) e `red green blue` (uchar); per la mesh anche `element face F` con `property list uchar int vertex_indices` (4 indici per quadrilatero). Le righe si scrivono con `np.savetxt` (veloce, ~un secondo per 160 mila righe). Il colore interno è in **RGB** (l'immagine di OpenCV è in BGR: si scambia).

Controllato **[MISURATO]**: per i file di `obj01` le righe dopo l'header sono esattamente `vertici + facce` dichiarati, tutte le facce hanno 4 vertici e gli indici sono validi; colori 0–255 e coordinate nei limiti del modello. **Non ho potuto aprire i file in MeshLab** (non disponibile nell'ambiente): la struttura è validata, l'anteprima è disegnata con OpenCV. Dimensioni di `obj01`: `_cubes.ply` ~4,7 MB, `_voxels.ply` ~5,5 MB.

## 6. L'anteprima (`render_preview`)

Disegno "a painter": si ruotano i vertici per il punto di vista voluto, si scartano le facce rivolte dall'altra parte, si ordinano dal più lontano al più vicino e si riempiono con `fillConvexPoly` in proiezione ortografica, con ombreggiatura piatta (luce fissa). Quattro viste: fronte, lato, retro, obliqua. È solo OpenCV, coerente con il vincolo del progetto, e mostra subito (senza MeshLab) che il modello è giusto e colorato. Nelle viste si riconosce il tucano con becco giallo e rosso, testa bianca, ali arancioni e il disco giallo alla base.

## 7. Limiti

- **Il disco giallo alla base** è la fetta di bicchiere inclusa con Zmin = 88 mm.
- **Qualche voxel grigio-bluastro ai bordi**: il telo che resta tra i campioni; la mediana lo riduce ma non lo annulla. Su `obj03` c'è una zona grigia sul lato del pacchetto che non ho approfondito (potrebbe essere una etichetta grigia reale).
- **Colori "piatti" per voxel**: ogni faccia ha un solo colore; non c'è texture sub-voxel.
- **Facce ±Z senza campioni propri** (vedi sopra).
- **Ombreggiatura dell'anteprima**: solo illustrativa.

## 8. Alternative considerate

| Alternativa | Stato | Motivo |
|---|---|---|
| Solo nuvola di punti senza facce | **[MISURATO]** | risultato visivo povero (punti sparsi), è la versione iniziale |
| Un colore per voxel | **[MISURATO, come ripiego]** | più semplice, ma perde il colore specifico della faccia dove c'è; è il ripiego per ±Z |
| Vertici condivisi + colore per vertice | **[VALUTATO]** | superficie "liscia" con colori sfumati: perde l'aspetto a cubi del professore |
| Marching cubes / Poisson per una mesh liscia | **[VALUTATO]** | il testo chiede voxel; niente scikit-image/Open3D |
| PLY binario | **[VALUTATO]** | più piccolo e veloce, ma l'ASCII si ispeziona a occhio e MeshLab lo legge ugualmente |
| Colore senza test di visibilità | **[VALUTATO]** | i voxel nascosti prenderebbero il colore di quelli davanti |
| Media invece di mediana | **[VALUTATO]** | sensibile ai campioni sul bordo (blu del telo) |
| Texture mapping completo | **[VALUTATO]** | fuori dallo scopo: il testo chiede voxel |

## 9. Uso

```bash
python export_ply.py --in results/carving/carving_obj01_pnp.npz
python export_ply.py --in results/carving/carving_obj03_pnp.npz --color-step 5   # più frame per il colore
python export_ply.py --in results/carving/carving_obj01_pnp.npz --no-color       # senza leggere il video
python export_ply.py --in results/carving/carving_obj01_pnp.npz --surface-points # anche il vecchio file
```
Video e pose si deducono dal nome del `.npz` (`data/obj01.mp4`, `results/poses_obj01.npz`), oppure con `--video`, `--poses`, `--method`. Il programma richiede `pose.py` e `silhouette.py` (per il colore).

## 10. Domande tipiche all'orale

- *Perché esportare sia i punti sia le facce?* I punti (tutti i voxel interni) sono la lista richiesta; le facce danno una visualizzazione solida.
- *Perché il test con z-buffer?* Senza, un voxel nascosto prenderebbe il colore di quello che lo copre.
- *Perché la mediana?* Scarta i campioni sbagliati dei frame in cui il voxel è sul bordo.
- *Perché le facce in alto e in basso non hanno colore proprio?* La camera sta all'altezza dell'oggetto e non le vede; prendono il colore del voxel.
- *Perché il disco giallo in basso?* È la fetta di bicchiere inclusa con Zmin = 88 mm.
