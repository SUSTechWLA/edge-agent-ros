#!/bin/bash
# SDD-192. The emulator binds model and control to the same deployment selection.
set -euo pipefail
role=${1:?missing role}
model=${EDGE_OLLAMA_MODEL:?missing model}
backend=${EDGE_ORIN_BACKEND:-auto}
keep=${EDGE_OLLAMA_KEEP_ALIVE:-10m}
if [[ $backend == auto ]]; then
    backend=ollama
    if [[ $model == qwen3:1.7b && $EDGE_OLLAMA_NUM_CTX == 8192 && $EDGE_OLLAMA_NUM_THREAD == 2 && $keep != 0 ]]; then
        backend=llamacpp
    fi
fi

case "$backend" in
    llamacpp)
        if [[ $model != qwen3:1.7b || $EDGE_OLLAMA_NUM_CTX != 8192 || $EDGE_OLLAMA_NUM_THREAD != 2 || $keep == 0 ]]; then
            echo "llamacpp requires qwen3:1.7b, 8192 context two threads and a resident model" >&2
            exit 64
        fi
        ;;
    ollama) ;;
    *) echo "unknown EDGE_ORIN_BACKEND" >&2; exit 64 ;;
esac

case "$role" in
    control)
        shift
        if [[ $backend == llamacpp ]]; then
            export EDGE_MODEL_ROUTES=/opt/edge/model_provider/llamacpp
            export EDGE_OLLAMA_KEEP_ALIVE=-1
        fi
        exec "$@"
        ;;
    check)
        if [[ $backend == ollama ]]; then
            exec /bin/ollama show "$model"
        fi
        exec 3<>/dev/tcp/127.0.0.1/11434
        printf 'GET /health HTTP/1.0\r\nHost: localhost\r\n\r\n' >&3
        read -r protocol status rest <&3
        [[ $protocol == HTTP/* && $status == 200 ]]
        ;;
    serve)
        if [[ $backend == ollama ]]; then
            exec /bin/ollama serve
        fi
        digest=3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6
        blob="/cache/models/blobs/sha256-$digest"
        printf '%s  %s\n' "$digest" "$blob" | sha256sum --check --status -
        exec /usr/lib/ollama/llama-server --model "$blob" --alias "$model" \
            --host 0.0.0.0 --port 11434 --no-webui --offline --ctx-size 8192 --parallel 1 \
            --threads 2 --threads-batch 2 --flash-attn auto -b 1024 -ub 1024 --keep 4 \
            --no-context-shift --load-mode none --jinja --reasoning off --cache-ram 0
        ;;
    *) echo "unknown Orin model role" >&2; exit 64 ;;
esac
