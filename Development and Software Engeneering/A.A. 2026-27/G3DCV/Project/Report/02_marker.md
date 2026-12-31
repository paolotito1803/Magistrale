# 02 – Rilevamento e decodifica del marker (`marker.py`)

## 1. Perché serve

La calibrazione dà K, ma per usare i frame insieme serve sapere, **per ognuno, da dove è stata scattata la foto rispetto all'oggetto**, cioè la posa `(R, t)`. Il piatto gira a velocità sconosciuta, quindi la posa va **misurata** a ogni frame. Il marker stampato sul piatto è la "àncora" visibile: ha dimensioni note e ruota insieme all'oggetto.

`marker.py` risolve la prima metà del problema: trovare nell'immagine i punti del marker e **associare a ciascuno le sue coordinate 3D**. La posa vera e propria la calcola `pose.py` (vedi `03_posa.md`).

## 2. Il marker

24 "marche" nere, ciascuna un **poligono a 5 vertici** (un vertice concavo, quattro convessi), disposte a raggiera ogni 15° attorno al centro. Dentro ogni marca ci sono 5 pallini che codificano l'indice in binario. Coordinate della marca 0 (mm, tabella del testo):

| Punto | (x, y, z) | Punto | (x, y, z) |
|---|---|---|---|
| A (vertice concavo) | (70, 0, 0) | D1 | (75, 0, 0) |
| B | (65, 5, 0) | D2 | (79,5, 0, 0) |
| C | (98, 5, 0) | D3 | (84, 0, 0) |
| D | (98, −5, 0) | D4 | (88,5, 0, 0) |
| E | (65, −5, 0) | D5 | (93, 0, 0) |

**Perché i pallini.** Le 24 marche sono quasi identiche: vedendone una nell'immagine non si sa quale delle 24 sia, e se si sbagliasse indice la posa sarebbe ambigua a multipli di 15°. Il codice binario dice "questa è la marca k". Ci sono 24 marche e non una sola perché l'oggetto ne copre alcune: ne restano sempre visibili molte (**16–19 per frame** su `obj01`).

**Convenzioni adottate nel codice (verificate con i dati, vedi sez. 6):**
- l'ordine dei vertici nel modello 3D è **[A, E, D, C, B]** e le marche si ottengono ruotando di **−k·15°** (senso orario visto da +Z) attorno a Z;
- il bit 0 è il pallino **più vicino ad A** (D1);
- **pallino scuro (cerchio bianco mancante) = 1, cerchio bianco = 0**: è la convenzione del testo;
- `ID = Σ bit_k · 2^k`.

## 3. Flusso del codice, passo per passo

`detect_markers_frame(gray, markers)` fa tutto su un frame **già undistorto**.

### 3.1 Maschera binaria
`cv2.adaptiveThreshold(gray, 255, ADAPTIVE_THRESH_GAUSSIAN_C, THRESH_BINARY_INV, 31, 7)`: ogni pixel si confronta con la media gaussiana del suo intorno 31×31 meno 7. Le marche (scure) diventano bianche. **Perché adattiva e non Otsu**: l'illuminazione sul piatto non è uniforme (riflessi, ombra del bicchiere), e una soglia *globale* sposta i bordi in modo diverso nelle varie zone. Misurato in sez. 5.

### 3.2 Contorni e filtro per area
`findContours(mask, RETR_CCOMP, CHAIN_APPROX_SIMPLE)`, poi si tengono solo i contorni **senza genitore** (`hierarchy[0][i][3] == -1`) con area tra 200 e 20000 px². **Perché `RETR_CCOMP`**: i contorni sono su due livelli: i bordi esterni dei blob bianchi e i *buchi* (i pallini bianchi dentro la marca nera sono buchi della marca). Si vogliono le marche e non i pallini. **Non si può usare `RETR_EXTERNAL`**: nella maschera la regione scura attorno al piatto (telo + bordo nero del piatto) forma un'unica grande regione con un buco (il piatto bianco) e le marche sono "isole" dentro quel buco; `RETR_EXTERNAL` restituisce solo il contorno più esterno e **non trova nessuna marca** (misurato: 0 contorni in range). **[MISURATO]**

### 3.3 Approssimazione poligonale
`approxPolyDP(c, 0.025 · perimetro, True)` e si tengono i poligoni con **esattamente 5 vertici**. Il parametro `ε = 0,025·perimetro` è un compromesso: il vertice concavo A è una tacca poco profonda (A sta a x = 70, B ed E a x = 65: 5 mm su una base di 10 mm), quindi un ε troppo grande la cancella e la marca diventa un rettangolo a 4 vertici. Misurato: da ε ≥ 0,03 si cominciano a perdere marche (da circa 14,7 a 11,8 per frame); con 0,015–0,025 i risultati sono equivalenti. **[MISURATO]**

### 3.4 `correct_contours`: un solo vertice concavo
Si normalizza il verso di percorrenza con l'area orientata (`contourArea(..., oriented=True)`), poi in ogni vertice si calcola il prodotto vettoriale 2D tra lo spigolo entrante e quello uscente, normalizzato (`sin` dell'angolo). Con il verso normalizzato, **un vertice concavo ha `sin > 0`**. Si accettano solo poligoni con **esattamente un vertice concavo**; se qualche `|sin| < 0,05` il poligono è degenere (tre punti quasi allineati) e si scarta. Perché funziona anche in prospettiva: una trasformazione proiettiva di un piano visibile preserva la convessità/concavità dei vertici.

Risultato misurato: su ~18,4 candidati a 5 vertici per frame, ~17,9 superano il test. **[MISURATO]**

### 3.5 `sorting_vertexes`: ordine canonico
Con `np.roll` si porta il vertice concavo in posizione 0: l'ordine diventa **A, E, D, C, B**, lo stesso del modello 3D. Questo è ciò che permette di accoppiare 2D e 3D punto per punto.

### 3.6 `refine_corners`: sub-pixel
`cornerSubPix` con finestra `(5, 5)` (cioè 11×11 pixel) su ognuno dei 5 vertici. I vertici di `approxPolyDP` sono punti *interi* del contorno e, agli angoli, il contorno binario è smussato: l'errore è di diversi pixel. Misurato in sez. 5: senza raffinamento i vertici sbagliano mediamente di circa 7 px; la finestra giusta è 5 (non 3). **[MISURATO]**

### 3.7 `decode_marker`: lettura dei bit
1. Il quadrilatero **E, D, C, B** della marca (la parte rettangolare, senza la tacca) viene raddrizzato con `getPerspectiveTransform` + `warpPerspective` in una **striscia 200×50**.
2. Nella striscia i pallini stanno sulla linea centrale (`y = 25`) alle posizioni `x = t·199`, con `t = (x_pallino − 65)/33 = 0,303; 0,439; 0,576; 0,712; 0,848`. Sono calcolati dalla tabella delle coordinate.
3. Per ogni pallino si fa la media di una patch 9×9 della striscia.
4. **Riferimento del nero**: 15° percentile dei pixel della striscia interna (esclusi i bordi dove potrebbe entrare carta bianca). Funziona perché i cerchi bianchi occupano al massimo il ~18% della striscia (caso peggiore: la marca 0, con tutti e 5 i cerchi bianchi), quindi il 15° percentile cade sempre sul nero.
5. Soglia `v_bg + 60`: patch più chiara → cerchio bianco → bit 0; altrimenti → bit 1.

Perché con una **soglia locale e relativa** e non assoluta: le marche in ombra o viste obliquamente hanno grigi diversi; il confronto "chiaro rispetto al nero della stessa marca" è invariante all'illuminazione. Sul video `obj01` la decodifica riesce nel 95–98% delle marche. **[MISURATO]**

### 3.8 Validazione degli ID
- **OOR** (out of range): ID fuori 0–23 → scartata. Sono quasi sempre **frammenti** di marca nascosti dal bicchiere o da un bordo, decodificati come "tutto scuro" (ID 31): su `obj01`, 781 frame su 842 ne hanno almeno uno, 756 volte con ID 31. Il filtro li scarta correttamente.
- **DUP**: due marche con lo stesso ID nello stesso frame → **entrambe** scartate (non si sa quale sia giusta).
- **INC** (incoerente): vedi 3.9.

### 3.9 Controllo di coerenza geometrica (`filter_inconsistent_marks`)
**Problema trovato misurando.** Un poligono sull'oggetto o sulla bicchiere può avere 5 vertici, un vertice concavo e persino decodificarsi con un ID valido e non duplicato (tipicamente 15 o 16, nascosti dal bicchiere): passa tutti i controlli precedenti e *rovina la posa*. Su 120 frame (30 per video), **4 frame avevano un errore di riproiezione fino a 119 px**.

**Soluzione.** Tutte le marche vere stanno sullo **stesso piano**, quindi i loro vertici devono essere spiegati da **una sola omografia** (piano del marker → immagine). Si stima l'omografia con RANSAC (soglia 5 px) su tutti i vertici e si scartano le marche con errore RMS > 8 px rispetto ad essa (servono almeno 3 marche). Dopo il filtro: frame con RMS > 5 px da 4 a **0** su 120, RMS massimo da 119 a 2,3 px, mediano 1,73 → 1,69. **[MISURATO]**

Delle 6 marche scartate, 4 erano falsi positivi evidenti (errore 275–531 px) e 2 erano marche probabilmente vere ma mal localizzate (8,5 e 8,8 px, vicino alla soglia); togliere anche quelle ha comunque migliorato la posa (RMS 2,35 → 1,37 e 2,80 → 2,11).

## 4. Il modello 3D: il caso del sistema "capovolto" **[MISURATO]**

Un errore istruttivo. Con l'ordine dei vertici A, B, C, D, E e rotazione **+15°** per marca si ottiene lo **stesso errore di riproiezione** (1,76 px) del modello corretto `[A, E, D, C, B]` con **−15°**. Ma il centro della camera risulta a **Z = −136 mm** invece di **+136 mm**: per punti **coplanari**, riflettere ogni marca su se stessa (ordine invertito) e invertire il verso di rotazione equivale a ribaltare l'intero sistema di 180° attorno a X, e l'immagine si spiega ugualmente bene. Il piano del marker è lo stesso, ma lo Z punta *dentro* il foglio, contro il testo ("Z uscente"), e la griglia di voxel sopra il marker sarebbe finita dalla parte sbagliata. **Il controllo `C_z > 0` è ciò che lo smaschera**; l'errore di riproiezione non basta.

## 5. Esperimenti che hanno guidato le scelte **[MISURATO]**

Tutti: 40 frame (10 per video), stessa pipeline a valle, PnP IPPE; l'RMS è la mediana.

**Soglia × finestra di `cornerSubPix`:**

| Maschera | Finestra | RMS mediano |
|---|---|---|
| Otsu globale | 3×3 | 3,56 px |
| Otsu globale | 5×5 | 2,69 px |
| Otsu globale | 7×7 | 1,70 px |
| adattiva (31, 7) | 3×3 | 1,78 px |
| **adattiva (31, 7)** | **5×5** | **1,49 px** *(dopo scarto delle marche anomale; senza scarto ~1,76)* |
| Otsu, nessun raffinamento | – | 4,08 px |

**Raffinamento alternativo con rette sui bordi** (fit sui punti del contorno binario e intersezione): 3,48 px (Otsu) / 2,53 px (adattiva): nessun guadagno. **Rette sui bordi in scala di grigi** (profilo d'intensità lungo la normale, attraversamento del livello medio, fit robusto): 1,75 → 1,64–1,67 px: guadagno minimo, ma complessità molto maggiore. Per questo si è tenuto `cornerSubPix`.

**Combinazioni di convenzioni (polarità × ordine dei bit × segno della rotazione):** una sola dà un errore basso e coerente. Con la polarità invertita ("chiaro = 1"), il **33%** delle marche (239 su 717) esce con ID fuori range (24–31), contro il 2,6% (19 su 717) con la convenzione del testo; l'ordine dei bit invertito manda l'errore a migliaia di pixel.

## 6. Perché non altre tecniche

| Alternativa | Stato | Motivo |
|---|---|---|
| **Canny + contorni** (come nella demo `pnpdemo.py`) | **[MISURATO]** | vedi sotto |
| Otsu globale | **[MISURATO]** | bordi spostati in modo disomogeneo; 3,56 px contro 1,78 px a parità di finestra |
| `RETR_EXTERNAL` | **[MISURATO]** | non trova nessuna marca (sono isole in un buco) |
| Hough (rette/cerchi) | **[VALUTATO]** | le rette dei lati si trovano già con il contorno; per i pallini, proiettare i punti noti e campionare è più robusto di cercare ellissi piccole e deformate dalla prospettiva |
| ArUco / AprilTag | **[VALUTATO]** | il marker è su misura (24 marche a pentagono con codice a pallini), non appartiene a un dizionario ArUco; il testo fornisce la geometria in `marker.svg` proprio perché la si implementi |
| SIFT/ORB + matching | **[VALUTATO]** | il marker è nero su bianco, senza texture, e con 24 elementi quasi identici: i descrittori sarebbero ambigui; inoltre la geometria è già nota, non serve riconoscere |
| Tracking (KLT, Kalman) tra frame | **[VALUTATO]** | rilevare a ogni frame non accumula deriva e legge l'ID a ogni frame; il tracking servirebbe solo per velocità, e qui il rilevamento costa ~18 ms a frame |
| Harris sull'intera immagine | **[VALUTATO]** | trova centinaia di angoli (pieghe del telo, piatto, bicchiere) senza dire quali sono del marker |
| Usare anche i centri dei pallini come punti | **[DA FARE]** | più punti, localizzabili con precisione sub-pixel (baricentro); però compaiono solo per i bit 0 (cerchio bianco) |

**Esperimento con Canny** (stesso resto della pipeline, 40 frame): Canny(50,150), dilatazione 3×3, tutti i contorni:

| Variante | Candidati con 1 vertice concavo | ID duplicati | Marche accettate | RMS mediano | Frame senza posa |
|---|---|---|---|---|---|
| soglia adattiva **[scelta]** | 19,9 | 0,0 | **18,4** | **1,76 px** | 0/40 |
| Canny, duplicati scartati | 33,2 | 14,1 | 3,0 | 7,57 px | 4/40 |
| Canny, 1 copia per ID | 33,2 | 14,1 | 17,1 | 48,12 px | 0/40 |
| Canny(30,90), 1 copia per ID | 33,5 | 14,1 | 17,0 | 21,85 px | 0/40 |
| Canny(50,150) senza dilatazione, 1 copia per ID | 8,1 | 3,6 | 3,9 | 1,50 px | 4/40 |

Perché Canny va male: produce **bordi sottili**, non regioni. Un tratto di 1 px chiuso genera **due contorni** (uno esterno e uno interno), quasi coincidenti, che approssimano entrambi a 5 vertici e decodificano lo stesso ID: ~14 ID duplicati per frame, e la regola "duplicati scartati" ne uccide quasi tutte (3 marche rimaste). Tenere una copia per ID ne salva 17, ma quella scelta è a caso tra il contorno interno e quello esterno (errore di decine di pixel). Senza dilatazione i bordi sono spesso aperti: pochi candidati (8,1) e 4 frame su 40 senza posa; l'RMS di 1,50 px è su ~4 marche per frame e non è confrontabile. Con la soglia, i blob sono **regioni piene** con gerarchia pulita: bordo esterno = marca, buchi = pallini. *Nota onesta:* la variante Canny è un adattamento semplice, non ottimizzato; con una gestione accurata dei contorni doppi potrebbe diventare competitiva, ma al prezzo di più complessità e senza vantaggi.

## 7. Risultati sul video intero `obj01` (842 frame)

- Marche accettate per frame: media 18,16 (min 16, max 19): 23 frame con 16, 38 con 17, 561 con 18, 220 con 19. **Ogni frame ha ≥ 80 punti** per il PnP.
- OOR in 781 frame (quasi sempre ID 31), DUP in 48 frame (5,7%), INC in 23 frame (2,7%).
- Costo: circa 18 ms a frame per il rilevamento.

## 8. Limiti

- L'errore sui vertici è **in gran parte sistematico**: il poligono nero rilevato risulta più piccolo del modello di circa 0,1–0,25 mm per lato (probabilmente l'alone della carta bianca sovraesposta). Vedi `03_posa.md`.
- I frammenti di marca vicini al bicchiere vengono decodificati male (OOR/DUP) e persi: ne restano comunque molte.
- Il marker è sempre visto molto di sbieco (camera a ~23° sul piano): le marche lontane sono molto schiacciate.

## 9. Domande tipiche all'orale

- *Perché `RETR_CCOMP` e non `RETR_EXTERNAL`?* Le marche sono isole nel buco della regione scura, `EXTERNAL` non le vede; `CCOMP` separa bordi esterni e buchi (i pallini).
- *Come si individua il vertice concavo?* Segno del prodotto vettoriale tra spigoli adiacenti, con il verso normalizzato dall'area orientata.
- *Perché si ordinano i vertici partendo da A?* Per accoppiare punto per punto i vertici dell'immagine con quelli del modello 3D.
- *Come si legge il codice?* Si raddrizza il rettangolo E-D-C-B, si campionano i 5 punti, soglia relativa al nero locale, scuro = 1.
- *Perché un controllo `C_z > 0`?* Il modello specchiato spiega ugualmente bene l'immagine; solo la posizione della camera lo svela.
- *A cosa serve il filtro INC?* Un falso poligono con ID valido rovina la posa; le marche vere sono coplanari e devono soddisfare una sola omografia.
