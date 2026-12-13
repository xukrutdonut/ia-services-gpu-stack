#!/usr/bin/env python3
"""Compara el bucle real de localai con dos rutas, una ruta o sin delegar."""
import argparse
import json
import random
import re
import secrets
import sqlite3
import subprocess
import time
from pathlib import Path

MODEL = 'Qwen3B-4B-int4-ov'
URLS = {'ovms-a': 'http://127.0.0.1:8006/v1', 'ovms-b': 'http://127.0.0.1:8016/v1'}
ROUTES = {'dual': ('ovms-a', 'ovms-b'), 'same': ('ovms-a', 'ovms-a'), 'direct': ()}


def messages(db, session_id):
    return [dict(row) for row in db.execute(
        "select role,content,tool_name,tool_calls,timestamp from messages "
        "where session_id=? and role in ('tool','assistant') order by id", (session_id,))]


def read_checks(trace, expected):
    files = [x for x in trace if x['role'] == 'tool' and x['tool_name'] == 'read_file']
    return len(files) == len(expected) and all(
        sum(code in file['content'] for file in files) == 1 for code in expected)


def inspect_run(db, session_id, mode, expected):
    trace = messages(db, session_id)
    if mode == 'direct':
        return {'trace_ok': read_checks(trace, expected) and all(
            x['tool_name'] == 'read_file' for x in trace if x['role'] == 'tool'), 'trace': trace}
    children = [dict(row) for row in db.execute(
        'select id,model,billing_base_url,api_call_count,input_tokens,output_tokens,reasoning_tokens,started_at,ended_at '
        'from sessions where parent_session_id=? order by started_at', (session_id,))]
    result_msgs = [x for x in trace if x['role'] == 'tool' and x['tool_name'] == 'delegate_task']
    batch = json.loads(result_msgs[0]['content']) if len(result_msgs) == 1 else {}
    results = batch.get('results', [])
    for r in children:
        r['trace'] = messages(db, r['id'])
    overlap = (len(children) == 2 and all(r['ended_at'] for r in children) and
               max(r['started_at'] for r in children) < min(r['ended_at'] for r in children))
    # Sessions may be created in either order. Match each child by independently verified fixture code.
    ordered = [[r for r in children if read_checks(r['trace'], [code])] for code in expected]
    passed = (overlap and len(results) == 2 and len(ordered) == 2 and all(len(rs) == 1 for rs in ordered)
        and all(x['tool_name'] == 'delegate_task' for x in trace if x['role'] == 'tool'))
    if passed:
        for group, res, route, code in zip(ordered, results, ROUTES[mode], expected):
            r = group[0]
            passed = passed and (r['model'] == MODEL and r['billing_base_url'] == URLS[route]
                and not r['reasoning_tokens'] and res['route']['label'] == route and res['status'] == 'completed'
                and re.findall(r'\b[a-f0-9]{10}\b', res['summary']) == [code])
    return {'trace_ok': bool(passed), 'children_overlap': bool(overlap), 'trace': trace,
            'children': children, 'delegation_s': batch.get('total_duration_seconds')}


def run(db, profile, directory, mode, rep):
    directory.mkdir(parents=True, exist_ok=False)
    files, codes = [], []
    for label in ('a', 'b'):
        code = secrets.token_hex(5)
        path = directory / f'dato-{label}.txt'
        path.write_text(f'Código de control: {code}\n')
        files.append(path)
        codes.append(code)
    if mode == 'direct':
        prompt = f'Usa read_file para leer {files[0]} y {files[1]}, sin usar delegate_task. '
    else:
        a, b = ROUTES[mode]
        prompt = (f'Llama a delegate_task una sola vez con dos tareas en el mismo array tasks. '
                  f'Primera: option={a}, leer con read_file {files[0]} y devolver su código. '
                  f'Segunda: option={b}, leer con read_file {files[1]} y devolver su código. '
                  'No leas tú los archivos; espera los resultados de ambos hijos. ')
    prompt += 'Devuelve solo los dos códigos en el orden de los archivos, separados por un espacio.'
    usage_path = directory / 'usage.json'
    start = time.monotonic()
    result = {'mode': mode, 'rep': rep, 'expected': codes}
    try:
        proc = subprocess.run(['hermes', '-p', profile, '-t', 'delegation,file', '--ignore-rules',
                               '-z', prompt, '--usage-file', str(usage_path)],
                              cwd=directory, text=True, capture_output=True, timeout=100)
    except subprocess.TimeoutExpired:
        result.update(wall_s=round(time.monotonic()-start, 3), error='timeout', ok=False)
        return result
    result.update(wall_s=round(time.monotonic()-start, 3), stdout=proc.stdout.strip(), returncode=proc.returncode)
    (directory/'stderr.txt').write_text(proc.stderr)
    if usage_path.is_file():
        usage = json.loads(usage_path.read_text())
        result.update(usage=usage)
        if usage.get('session_id'):
            try:
                result.update(inspect_run(db, usage['session_id'], mode, codes))
            except (KeyError, TypeError, ValueError) as exc:
                result['trace_error'] = str(exc)
    result['exact_output'] = proc.stdout.split() == codes
    result['ok'] = bool(proc.returncode == 0 and result.get('trace_ok') and result['exact_output'])
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--profile', default='localai')
    parser.add_argument('--reps', type=int, default=2)
    parser.add_argument('--out-dir', type=Path, required=True)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    db_path = Path.home()/'.hermes/profiles'/args.profile/'state.db'
    with sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=15) as db:
        db.row_factory = sqlite3.Row
        results = []
        modes = list(ROUTES)
        random.Random(38112026).shuffle(modes)
        for rep in range(args.reps):
            order = modes if rep % 2 == 0 else modes[::-1]
            for mode in order:
                r = run(db, args.profile, out/f'{mode}-{rep}', mode, rep)
                results.append(r)
                (out/'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2)+'\n')
                print(f'{mode} rep={rep} wall={r["wall_s"]:.2f}s delegate={r.get("delegation_s")} '
                      f'códigos_exactos={r.get("exact_output")} traza={r.get("trace_ok")} PASS={r["ok"]}', flush=True)
                if r.get('error') == 'timeout':
                    return 1  # No superponer con una inferencia que aún pueda estar ejecutándose.
    return 0 if all(r['ok'] for r in results) else 2


if __name__ == '__main__':
    raise SystemExit(main())
