# 03 – Stima della posa e validazione dei frame (`pose.py`)

## 1. Cosa si calcola e perché

Per ogni frame serve la posa `(R, t)` della camera rispetto al marker, tale che per ogni punto `X` del marker (mm):
```
X_cam = R · X + t           x ~ K · X_cam           u = x₀/x₂,  v = x₁/x₂
```
Con `(R, t)` si costruisce `P = K [R | t]` e il carving può proiettare i voxel. L'ingresso arriva da `marker.py`: `obj_pts` (N×3, mm, sul piano Z = 0) e `img_pts` (N×2, pixel, **immagine già undistorta**). Per questo a OpenCV si passa **distorsione = zeri**: la distorsione è già stata tolta con `remap`; correggerla di nuovo la correggerebbe due volte (verificato: sul frame 200 l'RMS salirebbe da 1,37 a circa 2,0 px).

Il testo del progetto chiede due metodi, da confrontare:

1. **Fattorizzazione dell'omografia H** (come a lezione);
2. **PnP** (`solvePnP`, suggerito `SOLVEPNP_IPPE`).

## 2. Metodo 1: PnP con IPPE (`pose_pnp`)

`cv2.solvePnP(obj_pts, img_pts, K, zeri, flags=SOLVEPNP_IPPE)` restituisce `rvec` (vettore di rotazione, 3×1) e `tvec`; `cv2.Rodrigues(rvec)` dà la matrice R. **IPPE** (Infinitesimal Plane-based Pose Estimation) è fatto apposta per bersagli **planari**: sfrutta Z = 0 e, poiché per un piano esistono due soluzioni quasi equivalenti (ambiguità di inclinazione), restituisce quella con l'errore di riproiezione minore. Servono almeno 4 punti coplanari; qui ne abbiamo 80–95.

Il PnP stima direttamente i **6 gradi di libertà** del moto rigido, minimizzando l'errore di riproiezione in pixel: R è una rotazione *per costruzione*.

## 3. Metodo 2: fattorizzazione di H (`pose_homography`)

Per i punti del marker `Z = 0`, quindi `r3` viene moltiplicata per zero:
```
x ~ K [r1 r2 r3 t] (X, Y, 0, 1)ᵀ = K [r1 r2 t] (X, Y, 1)ᵀ      ⇒      H = λ · K [r1 r2 t]
```
Passaggi:
1. `H = findHomography(piano XY → immagine)` con **tutti** i punti (minimi quadrati; non c'è bisogno di RANSAC perché i punti spuri sono già stati tolti da `marker.py`);
2. `A = K⁻¹ H = λ [r1 r2 t]`, con colonne `a1, a2, a3`;
3. `r1` e `r2` sono **unitari**, quindi `‖a1‖ ≈ ‖a2‖ ≈ |λ|`; con il rumore sono diverse, si **mediano**: `scale = 2/(‖a1‖ + ‖a2‖)`. Attenzione alle parentesi: `2/(a+b)`, non `2/a + b`;
4. il **segno** di λ è ignoto (H è definita a meno di un fattore con segno): si sceglie in modo che `t_z > 0` (il marker deve stare davanti alla camera): se `a3[2] < 0` si cambia segno;
5. `r1 = scale·a1`, `r2 = scale·a2`, `t = scale·a3`, `r3 = r1 × r2` (terzo asse ortogonale ai primi due e destrorso);
6. `[r1 r2 r3]` con il rumore **non è** esattamente una rotazione: si proietta sulla rotazione più vicina (in norma di Frobenius) con la SVD: `R = U · diag(1, 1, det(U Vᵀ)) · Vᵀ`. Il fattore `det` garantisce `det(R) = +1` anche nei casi degeneri (di norma è già +1 perché `r3 = r1 × r2` rende il determinante positivo).

Nota: dopo la proiezione SVD `t` non viene ricalcolato; è la procedura standard, e l'effetto è piccolo.

## 4. Errore di riproiezione e posizione della camera

- **Errore per punto** = distanza euclidea (in pixel) tra il punto misurato e quello riproiettato: `np.linalg.norm(diff, axis=1)`. Senza `axis=1` si otterrebbe *un solo numero* (la norma dell'intera matrice), cioè `√N` volte troppo grande.
- **RMS** = `√(media(distanza²))`. Si usa l'RMS e non la media delle distanze perché pesa di più i punti sbagliati (un punto fuori di 10 px su 90 si vede), ed è la convenzione di OpenCV.
- **Centro camera** nel sistema del marker: `C = −Rᵀ t`. Controlli: `C_z > 0` (camera "sopra" il piatto), raggio dall'asse Z e `|t|` quasi costanti.
- **Assi sull'immagine** (`draw_axes`): si proiettano l'origine e i punti a 60 mm lungo X, Y, Z con `P`. Se la posa è giusta, X punta alla marca 0, Y alla marca 18, Z esce dal piatto verso l'oggetto. È la verifica visiva più immediata. **[MISURATO sul frame 200: corretto]**

## 5. Valori di riferimento (frame 200 di `obj01`) **[MISURATO]**

| Grandezza | PnP | H |
|---|---|---|
| `rvec` | (2,1862; −0,5119; −1,7716) | – |
| `tvec` [mm] | (68,12; 2,22; 345,90) | (67,99; 2,27; 345,26) |
| RMS riproiezione | **1,369 px** (max 4,15) | 1,673 px |
| centro camera C [mm] | (292,3; −140,1; 138,7) | (292,4; −139,1; 137,8) |
| raggio dall'asse Z / \|t\| | 324,1 / 352,5 mm | – |
| differenza di rotazione H−PnP | – | 0,19° |

Il frame 1 dà RMS 1,609 (PnP) contro 2,858 (H), differenza di rotazione 0,54°.

## 6. Perché PnP batte H **[MISURATO]**

Su tutti i frame H ha errore più alto (tabella in sez. 8). Spiegazione: H è una trasformazione proiettiva a **8 parametri indipendenti** che non "sa" di dover descrivere un moto rigido: il vincolo di ortonormalità di `R` si impone **dopo**, con l'SVD, e questa correzione fa salire l'errore. Inoltre `findHomography` minimizza l'errore nello spazio dell'omografia, non quello della posa. PnP stima direttamente i 6 parametri del moto rigido. Le due pose sono comunque quasi uguali (rotazioni diverse di ~0,2–0,5°): il carving con le pose di H ricostruisce l'1–2% di voxel in meno, coerente con un errore di posa maggiore.

## 7. Validazione dei frame (`validate_poses`)

Una posa sbagliata in un frame fa tagliare via voxel veri **per sempre**, quindi vanno riconosciuti i frame sospetti **senza** conoscere la verità. Si usano proprietà note per costruzione: la camera è **ferma** e il piatto ruota, quindi *nel sistema del marker la camera percorre una circonferenza attorno a Z, a raggio e altezza costanti, con angolo che cresce regolarmente.*

Controlli in cascata (il primo che scatta dà la ragione dello scarto):

| Motivo | Condizione | Soglia |
|---|---|---|
| `few_marks` | marche accettate < `MIN_MARKS` | 4 (cioè 20 punti) |
| `no_pose` | PnP o H falliti | – |
| `rms` | RMS di PnP troppo alto | 4,0 px |
| `trajectory` | raggio o altezza del centro camera lontani dalla **mediana** | 6 mm |
| `step` | angolo del centro camera lontano dall'interpolazione tra frame vicini | 2,0° |

- **Perché la mediana** come riferimento per raggio e altezza: non si conosce a priori il raggio, e la mediana non è influenzata dagli outlier (la media sì).
- **Soglie dai dati**: sui video reali il raggio varia tra 323,5 e 325,0 mm e Z tra 134,9 e 138,7 mm, quindi 6 mm è larga ma esclude errori grossolani.
- **Controllo `step`**: ogni frame si confronta con l'interpolazione lineare tra il frame valido precedente e il successivo. Si scarta **un frame alla volta, il peggiore**, e si ricalcola: all'inizio si scartavano anche i due frame vicini a un salto, che lo usavano come riferimento. Il primo e l'ultimo frame non si possono testare.
- **Prova dei controlli**: si sono iniettati in dati reali 6 difetti noti (RMS alto, poche marche, posa fallita, raggio +20 mm, due salti angolari di +8° e −5°): sono stati scartati esattamente quei frame, e nessun altro. **[MISURATO]**

## 8. Risultati sui quattro video **[MISURATO]**

| Video | Frame | Validi | RMS PnP medio / max | RMS H medio / max | Rotazione | Giri | H meglio di PnP |
|---|---|---|---|---|---|---|---|
| obj01 | 842 | 842 | 1,73 / 2,74 | 2,15 / 3,98 | +0,949°/frame | 2,22 | 1 frame |
| obj02 | 645 | 645 | 1,76 / 2,59 | 2,22 / 3,98 | +0,940°/frame | 1,68 | pochi |
| obj03 | 491 | 491 | 1,73 / 2,52 | 2,12 / 3,93 | +0,939°/frame | 1,28 | pochi |
| obj04 | 607 | 607 | 1,72 / 2,73 | 2,10 / 4,18 | +0,958°/frame | 1,61 | pochi |

Rotazione costante e nello stesso verso in tutti i video, almeno un giro completo in ognuno. Nessun frame scartato: le soglie sono protezioni che sui dati forniti non intervengono.

**Prestazioni.** Tutta la pipeline per frame (lettura 6 ms, undistort 10 ms, marker 18 ms, PnP + H 2 ms) costa ~36 ms: 842 frame in ~30 s. Aprire il video **una sola volta** e calcolare le mappe di undistort una volta è essenziale: rileggere il video da capo a ogni frame (come farebbe `read_frame` chiamata in un ciclo) costerebbe ~28 minuti solo di lettura.

## 9. Perché l'errore sta a ~1,7 px e non sotto 1 px: analisi **[MISURATO]**

L'obiettivo del testo è < 1 px. Per capire da dove viene l'errore:

- **Per tipo di vertice**: il vertice concavo A ha errore 0,6–0,7 px, i quattro convessi 1,4–2,0 px.
- **Casuale o sistematico?** Riportando i residui sul piano del marker (in mm) e raggruppandoli per vertice fisico (marca, A…E) su 120 frame: spostamento medio sistematico 0,30 mm contro dispersione frame per frame 0,44 mm: il **69%** dell'errore è sistematico. Solo il 15% è uno spostamento comune a tutta la marca. Nessun andamento con l'ID della marca: non è un errore globale di scala.
- **Struttura dell'errore sistematico**: i vertici esterni C, D risultano spostati di circa 0,25 mm verso il centro della marca, quelli interni B, E di circa 0,3 mm verso l'esterno, e le larghezze sono ridotte di circa 0,25–0,5 mm: il poligono **nero rilevato è più piccolo del modello** di circa 0,1–0,25 mm per lato (probabilmente l'alone della carta bianca sovraesposta "mangia" il nero).
- **Rimedio provato**: restringere il modello della marca di δ mm per lato. Con **δ = 0,1 mm l'RMS medio scende da 1,75 a 1,44 px**; valori maggiori peggiorano (non è monotono, l'ottimo sta intorno a 0,1). **[MISURATO, DA INTEGRARE]**
- **Rimedi che non servono**: raffinamento LM della posa (`solvePnPRefineLM`): 1,75 → 1,75; fit delle rette sui bordi in scala di grigi: 1,75 → 1,64–1,67; cambiare calibrazione (k3 libero o fisso): 1,49 contro 1,56 sulle marche; l'undistort invece aiuta (senza: 1,87).
- **Oscillazione dell'altezza**: Z del centro camera oscilla con ampiezza 1,2 mm in un giro (e il raggio di 0,39 mm): probabilmente piccolo difetto di perpendicolarità tra marker e asse di rotazione. Non è errore di misura: è reale.
- **Ipotesi da verificare** **[VALUTATO]**: l'errore di riproiezione è misurato sul **piano del marker**; l'oggetto sta 90–170 mm sopra: un errore di rotazione di 0,2° a 350 mm di distanza vale circa 1,2 mm, cioè circa 6 px sull'immagine all'altezza dell'oggetto. L'RMS sul marker quindi non esaurisce l'errore che conta per il carving.

## 10. Altre scelte e alternative

| Alternativa | Stato | Motivo |
|---|---|---|
| `SOLVEPNP_ITERATIVE`, EPnP, P3P | **[VALUTATO]** | non sfruttano la planarità; IPPE è specifico per piani |
| `solvePnPRansac` sulla posa | **[VALUTATO]** | l'eliminazione degli outlier si fa a livello di **marca** (omografia RANSAC in `marker.py`), più naturale perché gli errori sono di marche intere |
| `solvePnPRefineLM` | **[MISURATO]** | nessun guadagno (1,75 → 1,75 px) |
| Fattorizzare H con minimi quadrati non lineari | **[VALUTATO]** | è esattamente ciò che fa PnP: sarebbe reinventarlo |
| Filtro di Kalman / smoothing temporale della posa | **[VALUTATO]** | il rumore è sistematico per il 69%: lisciare non lo toglierebbe; la validazione geometrica basta contro i salti |
| Vincolare le pose a una traiettoria circolare globale (R0 fisso + angolo per frame) | **[DA FARE]** | toglierebbe il rumore per frame, ma l'oscillazione reale di 1,2 mm in Z andrebbe modellata |
| `float32` per K e `dist` | **[MISURATO]** | si perde precisione e non si riproducono più i numeri di riferimento: si usa `float64` |

## 11. Domande tipiche all'orale

- *Perché `t_z > 0`?* H è definita a meno di un fattore con segno; il segno giusto è quello che mette il marker davanti alla camera.
- *Perché si media `‖a1‖` e `‖a2‖`?* Valgono entrambe |λ|; con il rumore differiscono, la media è una stima migliore.
- *Perché serve l'SVD?* Con il rumore `[r1 r2 r3]` non è ortonormale; l'SVD trova la rotazione più vicina.
- *Perché PnP è più accurato?* 6 parametri direttamente, vincolo di rigidità incluso; H ne stima 8 e impone il vincolo dopo.
- *Come sai che la posa è giusta senza il vero?* RMS di riproiezione, centro camera su circonferenza a raggio e altezza costanti, angolo regolare, assi disegnati sull'immagine.
- *Perché passi distorsione nulla a `solvePnP`?* L'immagine è già undistorta con la stessa K: farlo due volte corregge due volte.
