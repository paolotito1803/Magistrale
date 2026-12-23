
# Pipeline di Ricostruzione 3D – Piano di Implementazione

## Fase 1: `calibrate.py`

1. **Campionamento dei frame**
   - Campiona i frame a intervalli regolari.
   - Scarta quelli sfocati o troppo simili al precedente, ad esempio utilizzando la varianza del Laplaciano.
   - Mantieni almeno 20 viste con pose e inclinazioni diverse, che coprano tutta l'immagine (slide 658).

2. **Rilevamento degli angoli**
   - Applica `findChessboardCorners` sull'immagine in scala di grigi.
   - Raffina gli angoli con `cornerSubPix`.
   - I punti 3D della scacchiera si trovano sul piano $Z=0$.

3. **Calibrazione**
   - Utilizza `calibrateCamera` con 5 coefficienti di distorsione: $k_1$, $k_2$, $p_1$, $p_2$, $k_3$.

4. **Errore di riproiezione**
   - Utilizza `projectPoints` per calcolare l'errore di riproiezione medio e quello per ogni singola vista.
   - **(+)** Scarta le viste peggiori e ripeti la calibrazione.
   - Obiettivo: errore inferiore a $0,5$ pixel.

5. **Salvataggio**
   - Salva la matrice intrinseca `K`, i coefficienti `dist` e le dimensioni dell'immagine nel file `calibration.npz`.
   - Debug opzionale: confronta l'immagine prima e dopo l'applicazione di `undistort`.

## Fase 2: `marker.py`

1. **Correzione della distorsione**
   - Calcola una sola volta `initUndistortRectifyMap`, utilizzando `K` come nuova matrice.
   - Applica `remap` a ogni frame.
   - Da questo punto in poi, passa `np.zeros(5)` come vettore di distorsione.

2. **Modello 3D dei marker**
   - Definisci i vertici A..E e i punti D1..D5 di tutte le 24 marche.
   - Genera le geometrie ruotando quelle della marca 0 di $\pm k\cdot15^\circ$.
   - Il segno della rotazione è deciso nella Fase 0; il piano della marca utilizza la rotazione $-k\cdot15^\circ$.

3. **Individuazione dei candidati**
   - Esegui una binarizzazione robusta:
     - `adaptiveThreshold` invertito;
     - oppure Otsu.
   - Confronta i due metodi sui video `obj01..04`.
   - Trova i contorni esterni con `findContours`.
   - Applica un filtro per area minima e massima.
   - Approssima i contorni con `approxPolyDP`, usando un $\varepsilon$ proporzionale al perimetro.
   - Mantieni solamente i poligoni con 5 vertici.

4. **Controllo della geometria**
   - Rendi coerente il verso dei vertici utilizzando il segno dell'area orientata.
   - Il poligono deve avere **un solo vertice concavo**, identificato tramite il segno opposto del prodotto vettoriale.
   - Se questa condizione non è rispettata, scarta il candidato.

5. **Ordinamento dei vertici**
   - Ordina i vertici secondo la sequenza A, B, C, D, E, partendo dal vertice concavo.
   - **(+)** Controlla i rapporti tra le lunghezze dei lati:
     - $BC\approx DE\approx33$ mm;
     - $CD=10$ mm;
     - $AB\approx AE\approx7,1$ mm.
   - Utilizza una tolleranza ampia per tenere conto della prospettiva.
   - **(+)** Un ordinamento specchiato produce un RMS elevato: verifica questo comportamento una volta su un frame.

6. **Raffinamento sub-pixel**
   - Applica `cornerSubPix`.
   - **(+)** Dimensiona la finestra in funzione del lato più corto in pixel.
   - Correzione importante: il lato più corto non è C–D (10 mm), ma A–B e A–E (circa 7,1 mm).
   - In alternativa, esegui il fit delle rette sui lati e calcola le loro intersezioni.

7. **Decodifica del marker**
   - Calcola un'omografia locale dai 5 vertici canonici della marca 0 ai 5 vertici rilevati.
   - Proietta i punti D1..D5 e campiona una patch $3\times3$ oppure $5\times5$ attorno a ciascun punto.
   - **(+)** Utilizza una soglia locale calcolata come punto medio tra:
     - il livello di grigio del poligono nero;
     - il livello di grigio del piatto bianco immediatamente esterno.
   - Classifica i punti:
     - scuro = `1`;
     - bianco = `0`.
   - Dai 5 bit ottenuti ricava l'indice $k$ del marker.

8. **Validazione dell'identificativo**
   - Accetta solamente identificativi che soddisfano:

     $$
     0\leq k\leq23
     $$

   - Non accettare identificativi duplicati nello stesso frame.
   - Aggiungi le coppie corrispondenti a `obj_pts` e `img_pts`:
     - punto 3D della marca $k$;
     - vertice 2D rilevato.

9. **Collaudo progressivo**
   - **(+)** Procedi per gradi:
     1. un singolo frame;
     2. 10 frame;
     3. video completo.
   - Debug: visualizza poligoni, vertici, ID decodificato e marche scartate.

## Fase 3: `pose.py`

Il programma deve supportare il parametro:

```bash
--method {pnp,h}
```

### Metodo H

1. **Calcolo dell'omografia**
   - Utilizza `findHomography` per stimare la trasformazione dal piano XY all'immagine.
   - Applica RANSAC per individuare gli inlier.
   - **(+)** Mantieni gli inlier e utilizza esattamente gli stessi punti anche per PnP, altrimenti il confronto tra i due metodi non è equo.

2. **Ricostruzione dei parametri di posa**

   Calcola:

   $$
   M=K^{-1}H=[m_1\ m_2\ m_3]
   $$

   Il fattore di scala è:

   $$
   \lambda=\frac{\|m_1\|+\|m_2\|}{2}
   $$

   Scegli il segno di $\lambda$ in modo che la traslazione soddisfi $t_z>0$.

   Ricava quindi:

   $$
   r_1=\frac{m_1}{\lambda}
   $$

   $$
   r_2=\frac{m_2}{\lambda}
   $$

   $$
   t=\frac{m_3}{\lambda}
   $$

   Il terzo asse della rotazione è:

   $$
   r_3=r_1\times r_2
   $$

3. **Ortonormalizzazione**

   La matrice di rotazione ottenuta potrebbe non essere perfettamente ortonormale a causa degli errori numerici.

   Applica la decomposizione ai valori singolari (SVD):

   $$
   R=U\cdot
   \operatorname{diag}(1,1,\det(UV^T))
   \cdot V^T
   $$

### Metodo PnP

1. Utilizza `solvePnP` con il metodo `SOLVEPNP_IPPE`, applicandolo agli stessi inlier utilizzati dal metodo H.
2. Converti il vettore di rotazione nella matrice di rotazione tramite `Rodrigues`.
3. **(+)** Facoltativamente, migliora la stima con `solvePnPRefineLM`.

### Validazione della posa

1. **Errore di riproiezione**
   - Costruisci la matrice di proiezione:

     $$
     P=K[R|T]
     $$

   - Riproietta i punti e calcola l'RMS.
   - Obiettivo: errore inferiore a 1 pixel.
   - Scarta il frame se:
     - l'RMS supera circa $1,5$ pixel;
     - il numero di punti disponibili è troppo basso.

2. **(+) Coerenza temporale**

   La camera è fissa e il piatto ruota.

   Nel sistema di riferimento del marker, il centro della camera è:

   $$
   C=-R^TT
   $$

   Se l'origine è sul centro del piatto, il centro della camera dovrebbe descrivere una circonferenza attorno all'asse Z.

   Di conseguenza:
   - la distanza dall'asse Z dovrebbe rimanere quasi costante;
   - l'altezza dovrebbe rimanere quasi costante;
   - la traiettoria dovrebbe essere temporalmente regolare.

   Scarta i frame che si discostano eccessivamente da questa traiettoria o che presentano salti rispetto al frame precedente.

3. **Log dei risultati**
   - Registra l'RMS per ogni frame.
   - Calcola media, mediana e massimo per entrambi i metodi.
   - Conserva i risultati per poterli utilizzare durante l'orale.

## Fase 4: `silhouette.py`

1. **Conversione dello spazio colore**
   - Converti l'immagine in YUV oppure HSV.
   - **(+)** Stima automaticamente il colore dello sfondo da una zona sicura.
   - Presta attenzione agli elementi estranei presenti ai bordi: la scelta della zona va fatta osservando i video.
   - Calcola la distanza cromatica nello spazio UV.

2. **Soglia di segmentazione**
   - Applica Otsu sulla mappa delle distanze cromatiche.
   - In alternativa, utilizza soglie specifiche per ciascun video.

3. **Pulizia della maschera**
   - Applica `MORPH_OPEN` per rimuovere piccoli elementi e rumore.
   - Applica `MORPH_CLOSE` per chiudere piccole interruzioni.
   - Utilizza `connectedComponentsWithStats` per mantenere la componente principale.
   - Riempi gli eventuali buchi nella maschera.

4. **Gestione degli oggetti con colori simili allo sfondo**
   - Se un oggetto presenta colori vicini a quelli dello sfondo, utilizza eventualmente il metodo watershed.
   - Genera semi automatici:
     - sfondo certo ai margini;
     - oggetto certo ottenuto tramite erosione della maschera.

5. **Configurazione per video**
   - Memorizza i parametri specifici dei video `obj01..04` in un dizionario oppure in un file di configurazione.
   - L'elaborazione deve avvenire senza intervento manuale.

6. **(+) Robustezza della maschera**

   Un errore nella maschera può eliminare definitivamente voxel che non verranno più recuperati.

   Per ridurre questo problema:
   - utilizza una leggera dilatazione della maschera;
   - oppure integra il voto della Fase 5.

## Fase 5: `space_carving.py`, `ply_io.py`

1. **Costruzione della griglia 3D**
   - Genera una griglia $N\times N\times N$ nel sistema di riferimento del marker, utilizzando `meshgrid`.
   - Intervalli delle coordinate:

     $$
     X,Y\in[-L/2,L/2]
     $$

     $$
     Z\in[Z_{\min},Z_{\max}]
     $$

   - Imposta inizialmente $Z_{\min}\approx85$–$90$ mm.
   - Regola il valore osservando dove termina il supporto.
   - **(+)** Parti da un valore piccolo di $N$, circa 64, e successivamente aumenta a 100–128.

2. **Proiezione e aggiornamento dei voxel**

   Per ogni frame valido:

   - Costruisci la matrice di proiezione:

     $$
     P_i=K[R_i|T_i]
     $$

   - Proietta i voxel ancora presenti nell'immagine.
   - Calcola le coordinate $(u,v)$ arrotondate.
   - Mantieni solamente i voxel che soddisfano tutte le condizioni:
     - $x_2>0$;
     - il punto proiettato si trova all'interno dell'immagine;
     - `silhouette[v, u] > 0`.

3. **(+) Gestione dei voxel fuori dall'immagine**

   La politica relativa ai voxel che vengono proiettati fuori dall'immagine deve essere configurabile.

   Le possibilità sono:
   - rimuoverli, come previsto nel loro piano;
   - mantenerli, senza considerarli ancora incompatibili con la silhouette.

   La scelta definitiva dipende dall'osservazione dei video e dal fatto che l'oggetto rimanga sempre all'interno dell'inquadratura.

4. **(+) Alternativa basata sui voti**

   In alternativa alla rimozione immediata, si può utilizzare un contatore di osservazioni fuori dalla silhouette.

   Il voxel viene eliminato solamente quando raggiunge $k$ voti negativi.

   Questa soluzione è più costosa perché richiede di proiettare tutti gli $N^3$ voxel a ogni frame.

5. **Colore dei voxel (opzionale)**
   - Accumula il colore BGR dei voxel nei frame in cui risultano visibili.

6. **Debug**

   Prevedi un'opzione:

   ```bash
   --debug
   ```

   Visualizza:
   - poligoni rilevati;
   - vertici;
   - ID dei marker;
   - assi 3D;
   - punti rilevati e riproiettati;
   - RMS;
   - numero di voxel rimasti;
   - maschera in overlay;
   - proiezione dei voxel superstiti.

7. **Esportazione PLY**

   In `ply_io.py` implementa la scrittura di file PLY in formato ASCII.

   Ogni punto deve contenere:

   - coordinate `x y z`;
   - colore, se disponibile.

   Le coordinate devono essere espresse in millimetri.

## Fase 6: Test e Consegna

1. **Esecuzione dei test**
   - Esegui la calibrazione.
   - Esegui lo space carving sui video `obj01..04`.
   - Utilizza entrambi i metodi di stima della posa: H e PnP.
   - Registra:
     - RMS;
     - tempi di esecuzione;
     - numero di voxel finali.
   - **(+)** Confronta anche le due ricostruzioni ottenute.

2. **(+) Verifica quantitativa**

   Riproietta il modello 3D finale su alcuni frame e calcola l'intersezione su unione (IoU) tra la silhouette riproiettata e quella di riferimento.

   Questo permette di valutare quantitativamente quanto la ricostruzione 3D sia coerente con le immagini originali.

3. **Documentazione**
   - Inserisci commenti nel codice.
   - Prepara un file `README.md` con le istruzioni per eseguire il progetto.
   - Aggiungi una sezione precisa sull'utilizzo dell'AI.

4. **Consegna**

   Crea un archivio ZIP con il nome:

   ```text
   <nome>_<cognome>_exam.zip
   ```

   L'archivio deve contenere solamente:
   - sorgenti;
   - `README.md`.

   Non includere:
   - video;
   - immagini;
   - file `.ply`;
   - file di calibrazione.

   Carica l'archivio su Moodle almeno una settimana prima dell'orale, dopo aver prenotato tramite email.

5. **Preparazione all'orale**

   Ripassa il codice riga per riga e preparati a spiegare:

   - Perché PnP dovrebbe fornire risultati migliori rispetto al metodo H.
   - Perché $\lambda$ viene calcolata come media delle norme di $m_1$ e $m_2$.
   - Perché bisogna imporre $t_z>0$.
   - Perché vengono applicati i vincoli sulle concavità dei marker.
   - Qual è l'effetto del parametro $N$ sulla ricostruzione 3D.

   Tieni pronta anche una demo da eseguire dal vivo.
