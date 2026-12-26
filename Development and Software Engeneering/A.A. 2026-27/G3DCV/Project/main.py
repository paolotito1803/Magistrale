import argparse
from calibration import calibrate
from marker import marker

def parse_args_calibration():
    parser = argparse.ArgumentParser(description="Fase 1 - Calibrazione camera da video scacchiera")
    parser.add_argument("--video", default="data/calibration.mp4", help="Video della scacchiera")
    parser.add_argument("--out-npz", default="results/calibration.npz", help="Output calibrazione (.npz)")
    parser.add_argument("--out-json", default="results/calibration.json", help="Output calibrazione (.json)")
    parser.add_argument("--out-check", default="results/calibration_check.png", help="Immagine verifica undistort")
    parser.add_argument("--cols", type=int, default=9, help="Numero angoli interni per riga (10 quadrati -> 9)")
    parser.add_argument("--rows", type=int, default=6, help="Numero angoli interni per colonna (7 quadrati -> 6)")
    parser.add_argument("--square-size", type=float, default=1.0, help="Lato quadrato (arbitrario per soli intrinseci)")
    parser.add_argument("--target-samples", type=int, default=45, help="Campioni target nel primo passaggio")
    parser.add_argument("--min-views", type=int, default=20, help="Numero minimo viste valide richieste")
    parser.add_argument("--max-views", type=int, default=60, help="Numero massimo viste usate")
    # FIX: default True (prima False). Con --no-zero-tangent si stimano anche p1 e p2.
    parser.add_argument(
        "--zero-tangent",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Fissa p1=p2=0 (CALIB_ZERO_TANGENT_DIST). Default: attivo; --no-zero-tangent per il modello completo",
    )
    parser.add_argument("--show-debug", action="store_true", help="Mostra finestre live (disattivo di default)")
    return parser.parse_args()

def parse_args_marker():
    parser = argparse.ArgumentParser(description="Fase 2 - Rilevamento e decodifica fiducial marker")
    parser.add_argument("--video", default="data/obj01.mp4", help="Video dell'oggetto rotante")
    parser.add_argument("--calib", default="results/calibration.npz", help="File calibrazione (.npz)")
    parser.add_argument("--max-frames", type=int, default=None, help="Limite frame (es. 1, 10, None=tutto)")
    parser.add_argument("--step", action="store_true", help="Avanzamento manuale frame per frame (Spazio=play/pausa)")
    parser.add_argument("--no-debug", action="store_true", help="Disattiva finestre OpenCV")
    parser.add_argument("--debug-3d", action="store_true", help="Mostra la vista dall'alto 3D dei 24 marker ed esce")
    # FIX: soglia adattiva di default (prima Otsu). Con --no-adaptive si torna a Otsu globale.
    parser.add_argument(
        "--adaptive",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Usa adaptiveThreshold (default); --no-adaptive per Otsu globale",
    )
    parser.add_argument("--block-size", type=int, default=31, help="blockSize per adaptiveThreshold (dispari)")
    parser.add_argument("--C", type=int, default=7, help="Costante C per adaptiveThreshold")
    parser.add_argument("--min-area", type=float, default=200.0, help="Area minima contorno marker [px^2]")
    parser.add_argument("--max-area", type=float, default=20000.0, help="Area massima contorno marker [px^2]")
    parser.add_argument("--eps-factor", type=float, default=0.025, help="Fattore approxPolyDP (< 0.05)")
    # FIX: default 5 (prima 3): finestra 11x11 di cornerSubPix, errore di riproiezione molto piu' basso
    parser.add_argument("--win-size", type=int, default=5, help="Semi-dimensione finestra cornerSubPix")
    parser.add_argument("--min-contrast", type=float, default=60.0, help="Contrasto minimo puntino bianco vs sfondo")
    parser.add_argument("--max-mark-err", type=float, default=8.0,
                        help="Errore RMS massimo [px] di una marca rispetto all'omografia comune (0 = disattiva)")
    return parser.parse_args()

if __name__ == '__main__':
    calibrate(parse_args_calibration())
    marker(parse_args_marker())