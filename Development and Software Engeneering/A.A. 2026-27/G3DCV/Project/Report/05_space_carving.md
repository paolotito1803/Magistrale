# 05 – Space carving (`space_carving.py`)

## 1. L'idea

Si parte da un volume di voxel che contiene sicuramente l'oggetto. In ogni frame, ogni voxel si proietta sull'immagine con `P = K[R|t]`: se cade su un pixel di **sfondo** della silhouette, quel voxel **non può far parte dell'oggetto** (il raggio che lo attraversa arriva al telo senza toccare l'oggetto) e si elimina. Dopo tutti i frame restano solo i voxel che, in ogni vista, cadono dentro la silhouette: è il **visual hull** dell'oggetto (Kutulakos & Seitz, 2000, riferimento [1] del testo).

Il testo descrive la cosa come raggi che escono dalla camera; qui si fa l'operazione **equivalente e più veloce**: invece di lanciare un raggio per pixel e cercare i voxel attraversati, si **proiettano i centri dei voxel** (con una sola moltiplicazione matriciale NumPy) e si guarda la maschera nel pixel di arrivo. Il testo lo consente ("it is a reasonable simplification to consider each voxel as a single 3D point").

## 2. La griglia (nel sistema del marker, mm)

| Parametro | Valore | Motivo |
|---|---|---|
| X | [−62, 62] | l'oggetto più largo sta in X ∈ [−50, 56]: margine di 6 mm |
| Y | [−78, 78] | il pacchetto arriva a Y ∈ [−65, 70] |
| Z | [88, 172] | partenza sopra la tazza; oggetti fino a Z ≈ 166 |
| passo | 1 mm | vedi sotto |
| voxel | 125 × 157 × 85 = **1.668.125** | 20 MB in `float32` |

**Come si sono scelti i limiti [MISURATO].** Con una prima passata grossolana (cubo di ±120 mm, Z da 85 a 300 mm, 64 punti per asse, 262.144 voxel) si ricavano le dimensioni degli oggetti nel sistema del marker:

| Oggetto | Dimensioni dei voxel superstiti |
|---|---|
| tucano | 95 × 91 × 78 mm |
| dinosauro | 95 × 57 × 41 mm |
| pacchetto | 76 × 133 × 65 mm |
| statuina | 57 × 57 × 75 mm |

Una griglia comune a tutti e quattro, con almeno 6 mm di margine, semplifica (un solo insieme di parametri) e costa poco (il carving impiega ~8 ms a frame).

**Perché Zmin = 88 mm [MISURATO].** Contando i voxel superstiti per strato (passo Z di 1 mm), la tazza si vede come un **disco costante** (circa 540–570 voxel per strato da 2,4 mm di lato, raggio ≈ 33 mm) fino a Z ≈ 82–85 mm; poi la sezione cala man mano che entra l'oggetto. Il testo dice che l'oggetto sta circa 90 mm sopra il marker. Con Zmin = 88 la griglia parte appena sopra la tazza: include al massimo una sottile fetta di bicchiere (la "minima parte" voluta), che si vede nei modelli come un disco giallo alla base.

**Perché passo 1 mm.** A circa 350 mm di distanza 1 mm ≈ 4,8–5,4 px, mentre l'errore della maschera è 1–3 px (0,2–0,6 mm): un voxel più fine non aggiungerebbe precisione vera. E costa caro:

| Passo | Voxel | Memoria (3 × float32) |
|---|---|---|
| 2 mm | 214 mila | 2,6 MB |
| **1 mm** | **1.668.125** | **20 MB** |
| 0,5 mm | 13,2 milioni | 158 MB |

Dimezzare il passo moltiplica per 8 i voxel. Un'ottimizzazione possibile è rifare il carving a 0,5 mm solo sul riquadro stretto trovato dalla prima passata (**[DA FARE]**).

**Costruzione.** Tre sequenze equidistanti (una per asse) combinate con `meshgrid(indexing="ij")` e rimodellate in un array `(M, 3)` di `float32`. Con l'ordine `ij` il primo punto è (−62, −78, 88) e l'ultimo (62, 78, 172). L'array dei voxel superstiti torna a forma `(125, 157, 85)` (booleano) con un semplice `reshape`, perché l'ordine è coerente.

## 3. Proiezione e test di un frame

Per ogni frame con posa valida:
```
P = K [R | t]                               (3×4, float32)
h = X_voxel · P[:, :3]ᵀ + P[:, 3]            (tutti i voxel in un colpo: M×3)
w = h₂ (profondità);  u = rint(h₀/w);  v = rint(h₁/w)
```
Un voxel **sopravvive** se: `w > 0` (davanti alla camera), `(u, v)` è dentro l'immagine e dentro la ROI della maschera, e `mask[v, u] > 0`. Attenzione all'ordine degli indici: `mask[riga, colonna] = mask[v, u]`.

**Politica per i voxel fuori immagine o fuori ROI: si scavano.** Il testo lo dice ("voxel outside the silhouette are removed") e qui è anche giusto: se un voxel in **qualche** frame cade fuori dall'immagine, non può appartenere all'oggetto, perché l'oggetto sta sempre per intero dentro l'inquadratura. Lo si è verificato: **nessuno dei frame dei 4 video ha la maschera a contatto con i bordi della ROI**. È parametrizzabile (`outside_policy`): con oggetti che escono dal quadro andrebbe usato "keep".

## 4. Il ciclo sui frame

Una sola passata sul video, in ordine: per ogni frame si fa `remap` (undistort), si calcola la silhouette (`compute_silhouette`), si prende la posa dalla tabella e si scava. **Solo i voxel ancora vivi** si proiettano: all'inizio sono 1,7 milioni, dopo 100 frame circa 200 mila: per questo il carving costa circa 8 ms a frame nonostante la griglia grande. I frame con posa non valida (`valid = False`) si saltano.

Tempi sul video `obj01` (842 frame): circa 70 s in tutto, di cui il carving è una piccola parte; il resto è lettura, undistort e silhouette.

## 5. Risultati **[MISURATO]**

**Tutti i frame, pose PnP:**

| Video | Voxel finali | % della griglia | Bounding box dei superstiti (X; Y; Z) [mm] |
|---|---|---|---|
| obj01 | 161.673 | 9,7% | [−50, 48]; [−53, 42]; [88, 166] |
| obj02 | 63.858 | 3,8% | [−42, 56]; [−28, 27]; [88, 129] |
| obj03 | 172.457 | 10,3% | [−43, 37]; [−65, 70]; [88, 150] |
| obj04 | 48.696 | 2,9% | [−30, 27]; [−26, 27]; [88, 161] |

Il bounding box **non tocca** i limiti in X e Y della griglia (quindi la griglia non taglia l'oggetto); tocca solo il limite inferiore in Z, perché l'oggetto prosegue sotto 88 mm (è la base appoggiata sul bicchiere, che resta fuori per scelta).

**Convergenza su `obj01`** (voxel dopo N frame): 1 → 690.715; 2 → 683.808; 10 → 600.787; 100 → 199.327; 421 → 162.566; 842 → **161.673**. I primi 100 frame (circa 95° di rotazione) fanno quasi tutto; la seconda metà del video toglie solo lo 0,6%. Il testo chiede comunque di analizzare **tutti** i frame, quindi il passo è 1 di default.

**PnP contro H** (`obj01`): con le pose di H restano **158.737** voxel, −1,8% rispetto a PnP: pose leggermente più rumorose fanno scavare di più. Coerente con l'RMS più alto di H.

## 6. Come si è verificato che è giusto

1. **Conteggi esatti**: il programma dell'utente riproduce i miei numeri di riferimento (690.715 al frame 1, 161.673 alla fine).
2. **Sei viste del modello** (fronte, tre lati, dall'alto, obliqua): da ogni lato si riconosce il tucano: becco, testa, ali, corpo.
3. **Proiezione sui frame**: la superficie dei voxel, proiettata con le pose PnP sui frame 1, 250 e 500, copre l'oggetto. Restano visibili solo pezzetti arancioni vicino al bordo del bicchiere: la parte più bassa dell'oggetto, sotto Zmin.
4. **Bounding box** dentro la griglia (punto sopra).

## 7. Perché non altre tecniche

| Alternativa | Stato | Motivo |
|---|---|---|
| Lanciare i raggi dalla camera e cercare i voxel attraversati (come descrive il testo) | **[VALUTATO]** | equivalente ma molto più lento e difficile da vettorizzare; proiettare i centri è una moltiplicazione matriciale |
| Space carving "foto-consistente" (colore dei voxel tra le viste, voxel coloring) | **[VALUTATO]** | più generale (recupera concavità) ma richiede gestione della visibilità e della coerenza di colore; il progetto è esplicitamente "silhouette-based" |
| Octree / coarse-to-fine | **[VALUTATO, in parte provato]** | la griglia densa da 20 MB e 8 ms a frame non lo giustifica; una prima passata grossolana è servita per trovare le dimensioni. Utile solo per 0,5 mm |
| **Voto** ("scava solo se fuori in ≥ k frame") per robustezza alle maschere sbagliate | **[VALUTATO, DA FARE]** | costa di più (si proiettano **tutti** i voxel a ogni frame, non solo i vivi); con maschere accurate e margine di 3 px non serve. Il `--max-misses` citato nella docstring non è implementato |
| Marching cubes / superficie liscia | **[VALUTATO]** | non serve: il testo chiede voxel; niente scikit-image (solo NumPy/OpenCV) |
| Usare un frame su k | **[MISURATO]** | dopo 100 frame il risultato è già al 99,4%; il testo chiede tutti i frame |
| Griglia diversa per video, stimata dal carving grossolano | **[MISURATO, prototipo]** | funziona, ma una griglia comune è più semplice e sufficiente |
| Posa H invece di PnP | **[MISURATO]** | −1,8% di voxel: PnP è più accurato |

## 8. Limiti del visual hull e del progetto

- **Concavità.** Lo space carving con le silhouette non vede le concavità che non si riflettono sul contorno: la cavità scura della statuina e lo spazio tra le zampe del dinosauro restano "pieni" (tra l'altro, il riempimento dei buchi della silhouette lo rende ancora più evidente). Il modello è sempre un **sovrainsieme** dell'oggetto.
- **Effetto del passo dei voxel (N).** Più fine = più dettagli, fino al limite della precisione della maschera e della posa (circa 0,2–0,6 mm con il margine di 3 px).
- **Errore di posa e di maschera.** Una posa o una maschera sbagliata in **un** frame scava voxel veri per sempre: ecco perché le pose vengono validate e la maschera ha un margine.
- **Base dell'oggetto.** Sotto Zmin = 88 mm non si ricostruisce; restano fuori pochi millimetri della base.
- **Politica "fuori dall'immagine = scava"** vale finché l'oggetto sta sempre per intero nel quadro (vero qui).

## 9. Problemi noti nel codice (da sistemare)

1. **Dipende da `results/poses_<video>.npz`**, prodotto a parte da `pose.py --all`: se manca, il programma si ferma con `FileNotFoundError`. Il testo chiede un programma che prenda il video e produca i voxel senza intervento: va integrato il calcolo delle pose (due passate: pose e validazione, poi silhouette + carving). **[DA FARE]**
2. `inspect_single_frame` riassegna `params = params_for(video_path)` dentro la funzione: gli override da riga di comando (`--step`, `--z-min`, `--outside`) sono ignorati in quella modalità. **[DA FARE]**
3. `--max-misses` è in docstring ma non implementato. **[DA FARE]**
4. Import impliciti (`from pose import *`): funzionano perché i moduli importano a loro volta `os`, `argparse`, `np`; meglio import espliciti. **[DA FARE]**

## 10. Domande tipiche all'orale

- *Perché si proiettano i centri dei voxel invece di lanciare raggi?* È equivalente, e con NumPy è una sola moltiplicazione per frame.
- *Perché i voxel fuori dall'immagine si scavano?* L'oggetto sta sempre nel quadro; quello che si proietta fuori non è oggetto.
- *Cosa succede con una posa sbagliata?* Si scavano voxel veri: per questo validazione (RMS, traiettoria, salto angolare) e margine.
- *Che limiti ha il metodo?* Non recupera le concavità; il risultato è un sovrainsieme (visual hull).
- *Effetto del passo dei voxel?* Il costo cresce con il cubo; oltre circa 0,5 mm non si guadagna perché l'errore delle maschere è 1–3 px.
- *Perché dopo 100 frame il risultato è quasi fermo?* Circa 95° di rotazione ha già visto tutti i lati principali; le altre viste aggiungono poco.
