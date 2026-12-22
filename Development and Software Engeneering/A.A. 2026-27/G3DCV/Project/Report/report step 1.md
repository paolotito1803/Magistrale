
# Report Tecnico: Pipeline di Calibrazione della Camera con OpenCV

Questo documento riepiloga l'architettura dello script `calibration()`, descrivendo ogni componente implementato, la funzione svolta dalle singole istruzioni e le motivazioni tecniche dietro le scelte progettuali e le correzioni applicate.

L'obiettivo della pipeline è stimare i **parametri intrinseci** (matrice `K`) e i **coefficienti di distorsione della lente** (`dist`) di una videocamera a partire dal video `data/calibration.mp4`, mettendo in corrispondenza la geometria 3D nota di una scacchiera piatta con la sua proiezione 2D in pixel su più fotogrammi.

## 1. Preparazione del Video e del Modello 3D

Prima di iniziare l'analisi dei fotogrammi, lo script inizializza i metadati del video, le strutture dati di raccolta e il riferimento geometrico della scacchiera.

| Componente / Variabile | Cosa fa | Perché è stata scelta questa soluzione |
|---|---|---|
| `video = cv2.VideoCapture(...)` | Apre il flusso video `data/calibration.mp4`. | Permette di leggere i frame uno alla volta senza caricare l'intero filmato in memoria. |
| `step = int(...FRAME_COUNT // 40)` | Calcola l'intervallo di campionamento per analizzare circa 40 fotogrammi distribuiti sul video. | Analizzare ogni frame rallenterebbe inutilmente il calcolo e introdurrebbe viste quasi identiche. 40 campioni ben distribuiti offrono angolazioni diverse e migliorano la stabilità della stima. |
| `width`, `height` | Estraggono la risoluzione orizzontale e verticale tramite `video.get(cv2.CAP_PROP_FRAME_WIDTH / HEIGHT)`, convertendola in interi. | Devono essere letti **prima** di `video.release()`, perché a flusso chiuso `get()` restituisce `0`. Vanno passati come `(width, height)`, a differenza di `.shape` di NumPy, che usa `(altezza, larghezza)`. |
| `rows, cols = 6, 9` | Definisce il numero di **angoli interni** della scacchiera: 6 righe × 9 colonne = 54 punti. | OpenCV non conta i quadrati, ma le intersezioni interne tra quadrati bianchi e neri. |
| `grid_y, grid_x = np.mgrid[0:rows, 0:cols]` | Genera le matrici con gli indici di riga (`0..5`) e colonna (`0..8`). | Costruisce automaticamente tutte le 54 coppie ordinate degli incroci, evitando errori manuali. |
| `objp` (`shape (54, 3)`, `float32`) | Tabella 3D fissa con le coordinate `(X, Y, 0)` della scacchiera, riempita appiattendo `grid_x.ravel()` e `grid_y.ravel()`. | La scacchiera è piana, quindi si pone $Z=0$ per tutti i punti. Le unità sono relative al lato del quadrato (1 unità = 1 casella), sufficienti per stimare correttamente `K` e `dist`. Il tipo `np.float32` è richiesto dalle funzioni C++ di OpenCV. |
| `objpoints`, `output` | Due liste parallele che accumulano rispettivamente i punti 3D e i punti 2D per ogni fotogramma valido. | `cv2.calibrateCamera` richiede una corrispondenza 1-a-1 tra i due elenchi: lo stesso indice `i` deve collegare la griglia 3D reale agli angoli 2D trovati nel frame `i`. |
| `criteria` | Tupla `(cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)`. | È definita **fuori dal ciclo** perché è invariante. Indica al raffinamento sub-pixel di arrestarsi quando raggiunge 30 iterazioni oppure quando lo spostamento è inferiore a `0.001` pixel. |

## 2. Estrazione dei Frame e Raffinamento Sub-Pixel

All'interno del blocco `if video.isOpened():`, un ciclo `while True` legge il video sequenzialmente fino alla fine (`not ok`) ed elabora solamente i fotogrammi che soddisfano la condizione `idx % step == 0`.

### 2.1 Conversione in scala di grigi

```python
cv2.cvtColor(..., cv2.COLOR_BGR2GRAY)
```

Il rilevamento degli incroci si basa sul contrasto bianco-nero.

Ridurre l'immagine da 3 canali BGR a 1 canale (`new_frame`) rende l'algoritmo più veloce ed è un requisito per `cornerSubPix`.

### 2.2 Rilevamento grezzo degli angoli

```python
inside, angle = cv2.findChessboardCorners(new_frame, (9, 6))
```

La funzione verifica se tutti i 54 incroci sono visibili nel fotogramma.

Se `inside` è `True`, `angle` contiene un array di forma `(54, 1, 2)` in `float32`, con le posizioni 2D approssimative in pixel.

Se il rilevamento fallisce, il frame viene scartato.

### 2.3 Raffinamento sub-pixel

```python
angle = cv2.cornerSubPix(
    new_frame,
    angle,
    (11, 11),
    (-1, -1),
    criteria
)
```

Il raffinamento viene eseguito **dentro `if inside:` e prima dell'inserimento nelle liste**, seguendo il flusso logico:

**Rilevo → Affino → Salvo**

**Perché si applica a `angle` e non a `objp`?**

`cornerSubPix` analizza le sfumature di grigio nell'immagine 2D `new_frame` per centrare meglio gli incroci rilevati in pixel (`angle`).

`objp`, invece, rappresenta il modello 3D fisso del mondo reale e non deve mai essere alterato.

**Scelta dei parametri geometrici:**

- `winSize = (11, 11)`: indica metà del lato della finestra di ricerca attorno a ogni incrocio, quindi un'area effettiva di $23\times23$ pixel.
- `zeroZone = (-1, -1)`: disattiva l'esclusione della zona centrale.

### 2.4 Salvataggio delle corrispondenze

```python
output.append(angle)
objpoints.append(objp)
```

- `output.append(angle)` salva i punti 2D appena raffinati.
- `objpoints.append(objp)` aggiunge la corrispondente copia del modello 3D.

In questo modo, le due liste mantengono le corrispondenze necessarie alla calibrazione.

## 3. Calibrazione Finale e Output Prodotti

Terminato il ciclo, lo script rilascia il file video con `video.release()` ed esegue la stima globale tramite:

```python
error, K, dist, rvecs, tvecs = cv2.calibrateCamera(
    objpoints,
    output,
    (width, height),
    None,
    None
)
```

### 3.1 Ordine degli argomenti

OpenCV richiede:

1. `objpoints`: punti 3D.
2. `output`: punti 2D.
3. `(width, height)`: risoluzione del fotogramma.

Gli ultimi due argomenti, impostati a `None, None`, indicano di stimare `K` e `dist` da zero, senza fornire valori iniziali.

### 3.2 Significato dei cinque valori restituiti

| Output | Tipo / Forma | Significato pratico |
|---|---|---|
| `error` | `float` | Errore RMS medio di riproiezione in pixel: misura la distanza tra i punti 2D rilevati e quelli 3D riproiettati con i parametri stimati. Un valore inferiore a 1 pixel indica generalmente una calibrazione accurata. |
| `K` | Matrice `3×3` | Matrice intrinseca della camera: contiene le lunghezze focali in pixel ($f_x$, $f_y$) e il centro ottico dell'immagine ($c_x$, $c_y$), normalmente vicino a `width / 2` e `height / 2`. |
| `dist` | Vettore `1×5` | Coefficienti di distorsione radiale ($k_1$, $k_2$, $k_3$) e tangenziale ($p_1$, $p_2$), utilizzati per correggere gli effetti "a barile" o "a cuscino" della lente. |
| `rvecs` | Lista di vettori `3×1` | Orientazione (rotazione nello spazio 3D) della scacchiera rispetto alla camera per ciascun frame valido. |
| `tvecs` | Lista di vettori `3×1` | Posizione (traslazione nello spazio 3D) della scacchiera rispetto alla camera per ciascun frame valido. |

### 3.3 Interpretazione dei parametri

La matrice intrinseca `K` descrive le caratteristiche interne della videocamera e permette di collegare le coordinate della scena alle coordinate in pixel.

I coefficienti `dist` descrivono invece le deformazioni introdotte dalla lente.

I vettori `rvecs` e `tvecs` descrivono la posa della scacchiera rispetto alla videocamera in ogni fotogramma utilizzato.

## 4. Evoluzione del Codice e Versione Finale

Durante lo sviluppo sono stati individuati e risolti sei nodi critici che impedivano il corretto funzionamento dello script.

1. **Popolamento di `objp`**
   - Utilizzo di `.ravel()` per appiattire correttamente `grid_x` e `grid_y` nelle colonne `X` e `Y`.
   - Utilizzo del metodo `.append(objp)` al posto della chiamata diretta con parentesi.

2. **Ordine dei parametri in `calibrateCamera`**
   - Inversione dell'ordine per passare prima `objpoints` (3D) e poi `output` (2D).

3. **Risoluzione del video**
   - Sostituzione di `(cols, rows)` e delle costanti nude `cv2.CAP_PROP_FRAME_WIDTH / HEIGHT` con i valori reali `width` e `height`, estratti tramite `int(video.get(...))` prima di `video.release()`.

4. **Completamento di `criteria`**
   - Aggiunta dei due limiti numerici (`30`, `0.001`) al flag combinato di terminazione.

5. **Posizione e input di `cornerSubPix`**
   - Spostamento della chiamata prima di `output.append(angle)`.
   - Passaggio dell'array 2D `angle` del frame corrente al posto di `output` o `objp`.

6. **Raccolta e ispezione dei risultati**
   - Assegnazione di tutti e cinque gli output di `calibrateCamera`.
   - Correzione del refuso `errpr` in `error` nelle istruzioni `print` di debug.
