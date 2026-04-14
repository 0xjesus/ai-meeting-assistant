#!/usr/bin/env python3.11
"""
Audio Catcher - Captura audio del sistema + micrófono para grabar juntas.
Usa parec (PulseAudio/PipeWire) que captura correctamente el audio del sistema.

Uso:
    python3.11 audio_catcher.py              # Graba sistema + micrófono
    python3.11 audio_catcher.py --system     # Solo audio del sistema
    python3.11 audio_catcher.py --mic        # Solo micrófono
    python3.11 audio_catcher.py --list       # Lista dispositivos

Presiona Ctrl+C para detener.
"""

import argparse
import datetime
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time


def get_default_sink():
    """Obtiene el sink (salida de audio) por defecto."""
    result = subprocess.run(
        ["pactl", "get-default-sink"],
        capture_output=True, text=True, timeout=5
    )
    return result.stdout.strip()


def get_default_source():
    """Obtiene la fuente (micrófono) por defecto."""
    result = subprocess.run(
        ["pactl", "get-default-source"],
        capture_output=True, text=True, timeout=5
    )
    return result.stdout.strip()


def list_devices():
    """Muestra dispositivos disponibles."""
    print("\n=== Fuentes de Audio (Entrada) ===\n")
    result = subprocess.run(
        ["pactl", "list", "short", "sources"],
        capture_output=True, text=True, timeout=5
    )
    default_source = get_default_source()
    default_sink = get_default_sink()
    for line in result.stdout.strip().split("\n"):
        parts = line.split("\t")
        if len(parts) >= 2:
            name = parts[1]
            marker = ""
            if name == default_source:
                marker = " <-- TU MICROFONO"
            elif name == default_sink + ".monitor":
                marker = " <-- AUDIO DEL SISTEMA"
            elif ".monitor" in name:
                marker = " (monitor)"
            print(f"  {name}{marker}")
    print()


def record_parec(source, wav_path, samplerate, stop_event):
    """Graba audio usando parec a un archivo WAV."""
    proc = subprocess.Popen(
        ["parec",
         "--device=" + source,
         "--format=s16le",
         "--channels=2",
         f"--rate={samplerate}",
         "--file-format=wav",
         wav_path],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE
    )
    stop_event.wait()
    proc.send_signal(signal.SIGINT)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def main():
    parser = argparse.ArgumentParser(description="Audio Catcher - Graba audio de tu junta")
    parser.add_argument("--list", action="store_true", help="Lista dispositivos")
    parser.add_argument("--mic", action="store_true", help="Solo micrófono")
    parser.add_argument("--system", action="store_true", help="Solo audio del sistema")
    parser.add_argument("--output", "-o", type=str, help="Archivo de salida")
    parser.add_argument("--samplerate", type=int, default=48000, help="Sample rate (default: 48000)")
    args = parser.parse_args()

    if args.list:
        list_devices()
        return

    # Por defecto: ambos
    if not args.mic and not args.system:
        args.mic = True
        args.system = True

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    outfile = args.output or f"grabacion_junta_{timestamp}.ogg"
    outpath = os.path.join(os.path.dirname(os.path.abspath(__file__)), outfile)
    samplerate = args.samplerate

    print("\n" + "=" * 50)
    print("  AUDIO CATCHER - Grabador de Juntas")
    print("=" * 50)

    default_sink = get_default_sink()
    default_source = get_default_source()
    monitor_source = default_sink + ".monitor"

    # Verificar que el monitor existe
    if args.system:
        check = subprocess.run(
            ["pactl", "list", "short", "sources"],
            capture_output=True, text=True, timeout=5
        )
        if monitor_source not in check.stdout:
            print(f"\n  ERROR: No se encontro monitor '{monitor_source}'")
            print("  Ejecuta con --list para ver dispositivos disponibles")
            return
        print(f"  Sistema:   {monitor_source}")

    if args.mic:
        print(f"  Microfono: {default_source}")

    print(f"  Archivo:   {outfile}")
    print(f"  Calidad:   {samplerate} Hz, stereo")
    print(f"\n  >>> Presiona Ctrl+C para DETENER <<<\n")

    stop_event = threading.Event()
    tmp_files = []
    threads = []

    # Grabar audio del sistema
    if args.system:
        sys_wav = tempfile.NamedTemporaryFile(suffix='_system.wav', delete=False).name
        tmp_files.append(("system", sys_wav))
        t = threading.Thread(target=record_parec,
                           args=(monitor_source, sys_wav, samplerate, stop_event),
                           daemon=True)
        t.start()
        threads.append(t)

    # Grabar micrófono
    if args.mic:
        mic_wav = tempfile.NamedTemporaryFile(suffix='_mic.wav', delete=False).name
        tmp_files.append(("mic", mic_wav))
        t = threading.Thread(target=record_parec,
                           args=(default_source, mic_wav, samplerate, stop_event),
                           daemon=True)
        t.start()
        threads.append(t)

    # Manejar Ctrl+C
    original_sigint = signal.getsignal(signal.SIGINT)
    def handler(sig, frame):
        stop_event.set()
    signal.signal(signal.SIGINT, handler)

    # Mostrar tiempo mientras graba
    start_time = time.time()
    try:
        while not stop_event.is_set():
            elapsed = time.time() - start_time
            mins = int(elapsed // 60)
            secs = int(elapsed % 60)
            print(f"\r  Grabando... {mins:02d}:{secs:02d}  ", end="", flush=True)
            stop_event.wait(1)
    except Exception:
        stop_event.set()

    signal.signal(signal.SIGINT, original_sigint)

    elapsed = time.time() - start_time
    mins = int(elapsed // 60)
    secs = int(elapsed % 60)
    print(f"\r  Grabando... {mins:02d}:{secs:02d}  ")

    # Esperar que terminen los hilos
    print("\n  Esperando grabaciones...")
    for t in threads:
        t.join(timeout=10)

    # Mezclar y comprimir con ffmpeg
    print("  Comprimiendo a OGG Opus...")
    try:
        if len(tmp_files) == 2:
            # Mezclar sistema + mic (con limpieza de ruido en el mic)
            sys_wav = tmp_files[0][1]
            mic_wav = tmp_files[1][1]
            # Filtros sobre el mic: highpass (quita zumbidos graves),
            # afftdn (denoiser FFT), noise gate (silencia cuando no hablas)
            filter_complex = (
                "[1:a]highpass=f=200,afftdn=nr=20,"
                "compand=attacks=0.05:decays=0.1:"
                "points=-80/-900|-50/-50|-20/-10|0/-3[mic];"
                "[0:a][mic]amix=inputs=2:duration=longest:"
                "dropout_transition=0:weights=1 1.5"
            )
            subprocess.run(
                ["ffmpeg", "-y",
                 "-i", sys_wav,
                 "-i", mic_wav,
                 "-filter_complex", filter_complex,
                 "-c:a", "libopus", "-b:a", "64k",
                 outpath],
                capture_output=True, timeout=600
            )
        else:
            # Solo una fuente
            wav_path = tmp_files[0][1]
            subprocess.run(
                ["ffmpeg", "-y",
                 "-i", wav_path,
                 "-c:a", "libopus", "-b:a", "64k",
                 outpath],
                capture_output=True, timeout=600
            )
    except Exception as e:
        print(f"  Error al comprimir: {e}")
        for name, path in tmp_files:
            print(f"  WAV temporal ({name}): {path}")
        return

    # Limpiar temporales
    for _, path in tmp_files:
        try:
            os.unlink(path)
        except OSError:
            pass

    if os.path.exists(outpath):
        size_mb = os.path.getsize(outpath) / (1024 * 1024)
        print(f"\n{'=' * 50}")
        print(f"  Grabacion guardada!")
        print(f"  Archivo:  {outpath}")
        print(f"  Duracion: {mins:02d}:{secs:02d}")
        print(f"  Tamano:   {size_mb:.1f} MB")
        print(f"{'=' * 50}\n")
    else:
        print("\n  ERROR: No se pudo crear el archivo.")
        for name, path in tmp_files:
            if os.path.exists(path):
                print(f"  WAV temporal ({name}): {path}")


if __name__ == "__main__":
    main()
