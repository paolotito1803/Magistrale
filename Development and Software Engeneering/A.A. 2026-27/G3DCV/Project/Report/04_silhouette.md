# 04 – Silhouette dell'oggetto (`silhouette.py`)

## 1. Cosa serve al carving e con quali costi di errore

Per ogni frame il carving vuole una **maschera binaria**: *oggetto* / *sfondo*. Una voxel si elimina se il suo centro si proietta su un pixel di sfondo. Gli errori hanno costi **asimmetrici**:

- un pixel dell'oggetto scambiato per sfondo **scava voxel veri e il danno è permanente**;
- un pixel di sfondo scambiato per oggetto lascia solo qualche voxel in più, che le altre viste di solito eliminano.

Quindi, **in caso di dubbio, oggetto**. Il prezzo è basso: a circa 350 mm di distanza 1 mm sono circa 4,8–5,4 px, quindi un margine di sicurezza di 3 px sulla maschera vale circa 0,55 mm, meno di un voxel da 1 mm.

**Cosa interessa davvero.** L'oggetto (il peluche o qualsiasi cosa stia sul bicchiere) e, al massimo, una piccola parte del bicchiere giallo. Il bicchiere è lontano dal colore del telo, quindi entra nella maschera da solo; non è un problema perché i voxel partono sopra la tazza (Zmin = 88 mm). Quanta tazza entra nel modello dipende da Zmin e non dalla soglia.

**Immagine su cui si lavora.** La maschera va calcolata sull'immagine **undistorta**: è quella in cui `P = K[R|t]` proietta i voxel.

## 2. Il problema come lo presentano i video **[MISURATO]**

Sfondo: un telo blu quasi uniforme con pieghe, più scuro vicino al piatto. Oggetti: tucano (arancione, bianco, giallo, con una piccola macchia blu-grigia), dinosauro (rosa), pacchetto (arancione, con involucro **bianco** e righe bianco/nere, quasi piatto), statuina (arancione-marrone, con una cavità scura). La camera è ferma, quindi telo, piatto e bicchiere sono sempre negli stessi punti dell'immagine.

Statistiche del telo nel rettangolo di sfondo `(x 30–250, y 30–1050)`, in Lab a 8 bit (media ± deviazione standard), su più frame:

| Video | L | a | b |
|---|---|---|---|
| obj01 | 102–105 ± 6 | 132,6 ± 0,7 | 97 ± 1,2 |
| obj02 | 105 ± 6 | 134–135 ± 0,7 | 94–95 ± 1,4 |
| obj03 | 106–110 ± 12 | 132,5–133 ± 1,1 | 97–98 ± 1,9 |
| obj04 | 113–114 ± 13 | 133,6 ± 1,1 | 96 ± 1,8 |

Il telo è molto uniforme (σ di a e b circa 1), quindi colori anche poco diversi sono distinguibili.

**Perché quel rettangolo.** Deve essere solo telo: si esclude la banda nera lasciata dall'undistort (circa 19 px ai lati, 5–9 px sopra e sotto) e si resta a sinistra (x < 250). L'oggetto, in 25 frame per video, non arriva mai a sinistra di x = 443 (minimi: 443, 655, 521, 484 px).

## 3. Il metodo, passo per passo

### 3.1 Modello dello sfondo (`estimate_background_model`)
Dal rettangolo (un pixel ogni 2, per velocità) si calcolano in Lab media e covarianza. Una passata di **potatura**: si tolgono i pixel oltre `5√2` sigma di distanza (per una gaussiana 2D è molto largo) e si ricalcola, per non farsi falsare da un pixel estraneo nel rettangolo. Il modello si ricalcola **a ogni frame** (22 ms): segue eventuali derive di esposizione automatica. Riusandolo, `compute_silhouette` costa 30 ms invece di 46.

### 3.2 Due misure per pixel (`foreground_score`)
- **`d_c`**: distanza di **Mahalanobis** della crominanza `(a, b)` dal colore medio del telo: `√(Δᵀ C⁻¹ Δ)`. Si usa la crominanza e non la luminanza perché l'ombra cambia la luminanza ma non il colore (stesso principio del *chroma keying*, slide 195 e `car_demo.py`).
- **`z_L`**: quanto il pixel è più **chiaro** del telo, in sigma: `max((L − μ_L)/σ_L, 0)`. Serve per il **bianco**: un involucro bianco o la testa bianca del tucano hanno una crominanza quasi neutra (a, b ≈ 128, cioè a 16–25σ dal telo, vicino a qualunque soglia ragionevole), ma una luminanza molto sopra il telo. Si contano solo i pixel più chiari, non quelli più scuri: in questo modo le ombre (più scure, stesso colore) non entrano nella maschera.

### 3.3 Soglie ricavate dal telo, non a mano
Un pixel è oggetto se `d_c > tol_c` **oppure** `z_L > tol_L`. In forma di punteggio: `score = max(d_c/tol_c, z_L/tol_L)`, oggetto se `score > 1` (è anche comodo da visualizzare: "quante volte supera la tolleranza").

Le tolleranze si calcolano dal **telo stesso**: si misura la distanza che i pixel di sfondo hanno dal modello (99,99° percentile) e la si moltiplica per un fattore di sicurezza: `tol_c = max(1,5 · p99,99(d_c), 6)` e `tol_L = max(2,5 · p99,99(z_L), 3)`. Risultato: `tol_c = 8,6σ` (obj01, obj02) o `11,6–11,8σ` (obj03, obj04); `tol_L = 4,3–5,0σ`. Valori misurati sul telo: `d_c` p99,99 ≈ 5–6 (obj01/02) e 9–11 (obj03/04), massimo fino a 12,9; `z_L` p99,99 ≈ 1,6–1,95, massimo 2,4. I fattori 1,5 e 2,5 sono **euristici**.

### 3.4 Regione di interesse (ROI)
La maschera si calcola solo nella ROI `x ∈ [250, 1000], y ∈ [30, 1050]`; fuori è 0. La ROI viene dalla **geometria**: la camera è ferma, quindi il cubo di voxel si proietta sempre nella stessa zona; la cima del bicchiere `(0, 0, 90)` cade a x ≈ 859 e un cubo che parte da Z ≥ 85 mm arriva al massimo a x ≈ 930–1000. Oltre, il telo vicino al piatto è più scuro e con soglie basse la maschera "sfonda" lungo il bordo (punteggio > 1 anche sul telo). Nel carving definitivo la ROI può diventare il riquadro del cubo proiettato. **[MISURATO]**

### 3.5 Pulizia (`clean_mask`)
1. **Apertura** 5×5 ellittica: toglie macchioline isolate;
2. **Chiusura** 21×21: chiude fessure e piccoli buchi;
3. **Componenti connesse** con area ≥ 2000 px: via i granelli, restano oggetto e bicchiere;
4. **Riempimento dei buchi**: si ridisegnano i contorni esterni pieni (occhi, righe nere, zone scure interne non restano buchi);
5. **Margine**: dilatazione di 3 px.

Ritorna `compute_silhouette(bgr, params)["mask"]` (0/255, frame intero). Parametri per video in `VIDEO_PARAMS` (oggi vuoto: gli stessi per tutti e quattro).

## 4. Esperimenti e perché **non** altre scelte **[MISURATO]**

### 4.1 Otsu sulla distanza: instabile
Nell'esplorazione iniziale si usava la soglia di Otsu sulla mappa di distanza: valori **14,8σ** su obj01 e **19,9σ** su obj03 (e 16,2 con la sola crominanza). Poiché il bianco sta a 16–25σ, in un video il piatto bianco entrava nella maschera e nell'altro no; le maschere coprivano il 12–42% del frame (includevano piatto, tazza e scatola: senza ROI né pulizia). Otsu cerca una soglia tra due popolazioni dominanti, ma qui le popolazioni sono tre (telo, oggetti colorati saturi, oggetti neutri): la soglia finisce in mezzo a una di esse. Meglio **soglie ancorate al telo**.

### 4.2 Solo crominanza: perde il bianco
Con la sola crominanza (statistiche corrette) sul pacchetto di obj03 (frame al 40%) l'area della maschera è 198k px a 6σ, 144k a 12σ e 74k a 25σ: già a 12σ il contorno rientra sulle righe bianco/nere, e a 25σ si perde circa metà del pacchetto (involucro e righe). A 6σ invece, su obj01, la maschera sfonda nel telo scuro vicino al piatto. Con la regola "crominanza **o** più chiaro" le parti bianche rientrano senza abbassare troppo la soglia della crominanza.

### 4.3 La somma pesata `√(d_c² + w·z²)` (proposta iniziale)
Con Otsu, la variante "crominanza + luminanza dei chiari" (peso 0,5) ha dato praticamente la stessa maschera della sola crominanza (area 12,58% contro 12,49% su obj03): perché con una sola soglia i due fenomeni (colore diverso, molto più chiaro) si confondono. L'**OR con due tolleranze** le tiene separate e interpretabili.

### 4.4 Una correzione importante: le statistiche inflazionate
Le prime statistiche del telo (σ di b ≈ 9, σ di L ≈ 30) erano **sbagliate**: il rettangolo includeva la banda nera dell'undistort. Con queste σ il bianco a 16–25σ sembrava "vicino al telo" (b: 30/9 ≈ 3,5σ) e la luminanza sembrava troppo rumorosa. Escludendo la banda (σ di b ≈ 1,2–1,9, σ di L ≈ 6–13) la situazione si è ribaltata. Lezione: **controllare sempre da dove vengono le statistiche** (vedi registro errori).

### 4.5 Lab o YUV
Il corso presenta YUV; OpenCV ha anche Lab. Sulle silhouette a parità di parametri, **IoU tra le due = 0,994–0,998** (6 frame per video). Si usa Lab; YUV è selezionabile con `--space yuv`.

### 4.6 Frame sospetti: non si guarda l'area
In un primo momento un frame era "sospetto" se l'area era < 50% o > 150% della mediana. In obj03 il criterio segnalava 42 frame, ma erano **giusti**: il pacchetto è piatto e nei frame 170–210 è visto di taglio. Ora si guarda il **salto tra frame consecutivi** (IoU < 0,9), la maschera vuota e il contatto con il bordo della ROI.

## 5. Risultati **[MISURATO]**

| Video | Frame | Area mediana [px] | IoU tra frame consecutivi (media / min) | tol_c | tol_L | Sospetti |
|---|---|---|---|---|---|---|
| obj01 | 842 | 165.070 | 0,992 / 0,977 | 8,6σ | 4,3σ | 0 |
| obj02 | 645 | 108.762 | 0,991 / 0,954 | 8,6σ | 4,5σ | 0 |
| obj03 | 491 | 230.988 | 0,984 / 0,952 | 11,6σ | 5,0σ | 0 |
| obj04 | 607 | 106.612 | 0,994 / 0,983 | 11,8σ | 4,6σ | 0 |

Visivamente: tucano (testa bianca e becco inclusi), pacchetto (involucro e righe), dinosauro (coda sottile) e statuina (cavità) hanno contorni accurati in tutti i frame controllati. Costo: circa 46 ms a frame (72 ms con le statistiche per il riepilogo): 35–60 s per video. Le maschere non si conservano: 842 maschere a piena risoluzione occuperebbero ~1,7 GB; il carving le ricalcola frame per frame.

## 6. Limiti noti

- **Il riempimento dei buchi è prudente ma riempie anche i buchi veri**: nel dinosauro lo spazio tra le zampe e il bicchiere è riempito, e il modello lì resta pieno. Lasciarlo aperto rischierebbe di "scavare un tunnel" nell'oggetto quando una zona dell'oggetto ha colore simile al telo (la macchia blu-grigia del tucano). Si preferisce sbagliare dal lato sicuro.
- **ROI fissa** (per ora): va bene perché la camera è ferma.
- I **fattori di sicurezza** (1,5×, 2,5×, margine 3 px) sono euristici: la verifica vera sarebbe confrontare il modello finale riproiettato con le maschere.
- Le ombre scure non vengono modellate: si ignorano perché si guardano solo i pixel più chiari, ma un oggetto scuro senza colore (nero) dipenderebbe dalla sola crominanza.

## 7. Alternative considerate

| Alternativa | Stato | Perché non usata |
|---|---|---|
| Soglia di Otsu sul grigio | **[VALUTATO]** | le pieghe del telo e le parti scure dell'oggetto si confondono; il telo ha L ≈ 100 ± 10 ma il bicchiere, il bianco, il nero dell'oggetto coprono tutta la scala |
| Otsu sulla distanza | **[MISURATO]** | soglia instabile (14,8σ–19,9σ), vedi 4.1 |
| Solo crominanza | **[MISURATO]** | perde il bianco (4.2) |
| Somma pesata crominanza + luminanza | **[MISURATO]** | maschera quasi identica alla sola crominanza con una soglia (4.3) |
| Distanza di Mahalanobis 3D (L, a, b) | **[MISURATO, parziale]** | provata con le statistiche sbagliate; in ogni caso una sola soglia per fenomeni diversi è meno interpretabile |
| K-means a 2 cluster | **[VALUTATO]** | serve un'inizializzazione (un centro ovvio c'è: il telo) ma non dà vantaggi rispetto a un modello gaussiano del telo già noto |
| Watershed (suggerimento del testo) | **[VALUTATO]** | utile quando oggetto e sfondo sono simili; qui il telo è molto diverso da tutti gli oggetti. Resta un'opzione di riserva con semi automatici |
| GrabCut | **[VALUTATO]** | richiede un'inizializzazione per frame, è lento (~secondi) e non è nel corso |
| Sottrazione dello sfondo con mediana temporale / MOG2 | **[VALUTATO]** | l'oggetto **ruota attorno al proprio asse** e occupa sempre il centro: la mediana lo includerebbe e MOG2 lo assorbirebbe nello sfondo |
| Top-hat per uniformare l'illuminazione (slide 296) | **[VALUTATO]** | non serve: con le statistiche corrette il telo è uniforme |
| Canny sul contorno dell'oggetto | **[VALUTATO]** | i bordi sono dentellati e aperti (peluche), servirebbe comunque una regione piena |
| Reti neurali di segmentazione | **[VALUTATO]** | non consentite (solo NumPy e OpenCV) |

## 8. Istogramma senza matplotlib

L'esplorazione iniziale usava `matplotlib` per gli istogrammi, **non ammesso** dal testo (solo NumPy e OpenCV). `save_score_histogram` disegna lo stesso grafico (telo e ROI, scala logaritmica, linea a `score = 1`) con OpenCV.

## 9. Domande tipiche all'orale

- *Perché crominanza e non grigio?* L'ombra cambia la luminanza ma non il colore; il telo ha colore quasi costante (σ ≈ 1).
- *Cos'è la distanza di Mahalanobis e perché qui?* Distanza normalizzata dalla covarianza del telo: "quante σ lontano dal telo"; la soglia è in unità indipendenti dal video.
- *Perché l'OR con la luminanza?* Il bianco è quasi neutro in crominanza (16–25σ, a ridosso della soglia) ma molto più chiaro del telo.
- *Come scegli le soglie?* Dalla distribuzione del telo stesso (percentile 99,99 × fattore), non a mano.
- *Perché un margine di 3 px?* Errori dal lato oggetto costano poco; dal lato sfondo scavano per sempre.
- *Perché non sottrarre lo sfondo con la mediana dei frame?* L'oggetto ruota sul proprio asse e sta sempre al centro.
