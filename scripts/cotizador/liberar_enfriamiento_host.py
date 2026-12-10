"""Reprograma la comprobación de fuente de expedientes humanos enfriados.

1404 votos humanos correctos siguen bloqueados por "Procedencia y licencia sin
confirmación documental completa" porque cada intento fallido guarda
`next_retry = ahora + 86400` en `documentacion.sqlite.expedientes`. Cuando la
causa del fallo fue únicamente el backoff de un host (`fuente_no_accesible` /
`host_en_espera`), ese enfriamiento de 24 h impide reintentar incluso después de
que el host vuelve a estar disponible.

Esta utilidad solo vuelve a programar la consulta: borra `next_retry` de esos
expedientes cuando el host está libre y purga de `cache` los errores cortos de
ese host. No cambia `documentos_confirmados`, no escribe votos ni grupos: la
confirmación sigue exigiendo el cotejo real contra la fuente.

Uso: liberar_enfriamiento_host.py <datos> [--aplicar]
"""
import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisiones_ia import identity_votes, records  # noqa: E402

import msvcrt  # noqa: E402

MISMATCH = {'licencia_no_coincide', 'atribucion_no_coincide',
            'copia_local_distinta_del_original', 'integridad_local'}
TRANSIENT = {'fuente_no_accesible', 'host_en_espera', 'HTTP_429', 'timeout',
             'URLError', 'HTTPError', 'socket.timeout', 'gaierror'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos', type=Path)
    parser.add_argument('--aplicar', action='store_true',
                        help='Sin esta marca solo se informa; no se escribe nada.')
    parser.add_argument('--inmediato', type=int, default=20,
                        help='Expedientes que vuelven a la cola sin espera.')
    parser.add_argument('--ventana', type=float, default=2400.0,
                        help='Segundos en los que se reparten los demas liberables. '
                             'Liberarlos todos a cero genera una ráfaga que Commons '
                             'responde con HTTP 429 y reenfria el host entero.')
    args = parser.parse_args()
    root = args.datos
    aplicar = args.aplicar
    ahora = time.time()

    with (root / 'documentacion.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print('Documentación ocupada por el ciclo de recuperación; no se toca nada.')
            return 0
        try:
            positives = {s for (_, s), v in identity_votes(root).items() if v == 'correcto'}
            inventory = {r['sha256']: r for r in records(root / 'consolidado.csv')}
            with closing(sqlite3.connect(str(root / 'documentacion.sqlite'))) as db:
                db.execute('PRAGMA busy_timeout=20000')
                hosts = {h: r for h, r in db.execute('SELECT host, retry FROM hosts')}
                libres = {h for h, r in hosts.items() if r <= ahora}
                print(f'hosts en espera: {len(hosts) - len(libres)}/{len(hosts)}; '
                      f'libres: {sorted(libres) or "-"}')
                print('nota: `request_json` consulta la tabla hosts antes de '
                      'cualquier petición, así que liberar durante un backoff no '
                      'genera tráfico extra; solo acelera el reintento.')

                liberables, ya = [], 0
                motivos = {}
                for sha, evidence in db.execute('SELECT sha, evidence FROM expedientes'):
                    if sha not in positives:
                        continue
                    doc = json.loads(evidence)
                    if doc.get('documentos_confirmados'):
                        ya += 1
                        continue
                    if (doc.get('next_retry') or 0) <= ahora:
                        continue
                    bloqueos = set(doc.get('bloqueos', []))
                    fila = inventory.get(sha) or {}
                    host = urlsplit(fila.get('fuente', '')).hostname
                    if bloqueos & MISMATCH:
                        motivo = 'mismatch_real'
                    elif not (bloqueos & TRANSIENT):
                        motivo = 'sin_fallo_transitorio'
                    elif not host:
                        motivo = 'sin_host'
                    else:
                        motivo = None
                    if motivo:
                        motivos[motivo] = motivos.get(motivo, 0) + 1
                        continue
                    liberables.append((sha, host))

                print(f'humanos confirmados: {ya}; liberables ahora: {len(liberables)}')
                for motivo, n in sorted(motivos.items(), key=lambda kv: -kv[1]):
                    print(f'  retenidos {motivo}: {n}')
                if not liberables:
                    return 0

                hosts_tocados = sorted({h for _, h in liberables})
                if aplicar:
                    # `next_retry` vive dentro del JSON de `evidence`; solo se
                    # vuelve a programar para que el ciclo vuelva a cotejar la
                    # fuente. Se reparte en el tiempo: liberarlos todos a cero
                    # dispara cientos de peticiones en el mismo instante y el
                    # host responde HTTP 429, con lo que vuelve a enfriarse.
                    reparto = {}
                    pendientes = sorted(liberables)
                    for index, (sha, _) in enumerate(pendientes):
                        if index < max(0, args.inmediato):
                            reparto[sha] = 0.0
                        else:
                            frac = (index - max(0, args.inmediato) + 1) / max(
                                1, len(pendientes) - max(0, args.inmediato))
                            jitter = (int(sha[:8], 16) % 97) / 97.0
                            reparto[sha] = ahora + args.ventana * (0.75 * frac + 0.25 * jitter)
                    for sha, momento in reparto.items():
                        row = db.execute('SELECT evidence FROM expedientes WHERE sha=?',
                                         (sha,)).fetchone()
                        if not row:
                            continue
                        doc = json.loads(row[0])
                        doc['next_retry'] = momento
                        db.execute('UPDATE expedientes SET evidence=?, updated=? WHERE sha=?',
                                   (json.dumps(doc, ensure_ascii=False), ahora, sha))
                    purgados = 0
                    cache_rows = db.execute('SELECT url, payload, retry FROM cache').fetchall()
                    for url, payload, retry in cache_rows:
                        if retry > ahora or urlsplit(url).hostname not in hosts_tocados:
                            continue
                        try:
                            data = json.loads(payload)
                        except ValueError:
                            continue
                        if isinstance(data, dict) and 'error' in data:
                            db.execute('DELETE FROM cache WHERE url=?', (url,))
                            purgados += 1
                    db.commit()
                    print(f'aplicado: {len(reparto)} expedientes reprogramados '
                          f'({sum(1 for v in reparto.values() if v <= ahora)} sin espera, '
                          f'ventana {args.ventana:.0f}s); '
                          f'{purgados} errores de caché caducos purgados en {hosts_tocados}')
                else:
                    print('modo seco: nada escrito. Usa --aplicar para reprogramar.')
                    for sha, host in liberables[:5]:
                        print(f'  ejemplo {sha[:16]} host={host}')
            return 0
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


if __name__ == '__main__':
    raise SystemExit(main())
