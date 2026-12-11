"""測試用的假 ComfyUI：接受 ComfyUI 的命令列參數，模擬 HTTP 與 WebSocket API。

Worker 的 managed 模式直接拿它當 main.py 啟動。prompt 裡的節點類別決定行為：
- Sleep：inputs.seconds 秒（預設 0.3）
- Fail：execution_error
- Crash：程序直接結束（模擬 ComfyUI 當掉）
- OOM：execution_error（顯示卡記憶體不足）
- NeedsModel：inputs.ckpt_name 不是 have.safetensors 時驗證失敗（value_not_in_list）
命令列帶 --fail-start 會立刻以代碼 3 結束（模擬參數錯誤）。
"""

import argparse
import asyncio
import json
import os
import sys

from aiohttp import web

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=8188)
parser.add_argument("--listen", nargs="?", const="0.0.0.0")
parser.add_argument("--fail-start", action="store_true")
args, _unknown = parser.parse_known_args()

if args.fail_start:
    print("fake comfy: --fail-start", flush=True)
    sys.exit(3)

NODES = ["Sleep", "Fail", "Crash", "OOM", "NeedsModel", "SaveImage", "KSampler"]
frees: list[int] = []
sockets: set[web.WebSocketResponse] = set()
history: dict[str, dict] = {}
queue: list[str] = []
running: dict[str, asyncio.Task] = {}
interrupted: set[str] = set()
received: list[dict] = []


async def broadcast(kind: str, data: dict) -> None:
    for ws in list(sockets):
        try:
            await ws.send_str(json.dumps({"type": kind, "data": data}))
        except Exception:
            sockets.discard(ws)


async def execute(prompt_id: str, prompt: dict) -> None:
    queue.append(prompt_id)
    try:
        await broadcast("execution_start", {"prompt_id": prompt_id})
        for node_id, node in prompt.items():
            ct = node.get("class_type")
            await broadcast("executing", {"node": node_id, "prompt_id": prompt_id})
            if ct == "Crash":
                os._exit(1)
            if ct in ("Fail", "OOM"):
                data = {"prompt_id": prompt_id, "node_id": node_id, "node_type": ct,
                        "exception_type": "RuntimeError", "exception_message": "故意失敗", "traceback": []}
                if ct == "OOM":
                    data.update(exception_type="torch.OutOfMemoryError",
                                exception_message="CUDA out of memory. Tried to allocate 2.00 GiB")
                await broadcast("execution_error", data)
                history[prompt_id] = {"status": {"status_str": "error", "completed": False, "messages": [["execution_error", data]]}}
                return
            seconds = float((node.get("inputs") or {}).get("seconds", 0.3)) if ct == "Sleep" else 0.05
            steps = 5
            for i in range(steps):
                if prompt_id in interrupted:
                    await broadcast("execution_interrupted", {"prompt_id": prompt_id, "node_id": node_id})
                    history[prompt_id] = {"status": {"status_str": "error", "completed": False,
                                                     "messages": [["execution_interrupted", {"prompt_id": prompt_id}]]}}
                    return
                await asyncio.sleep(seconds / steps)
                await broadcast("progress", {"node": node_id, "prompt_id": prompt_id, "value": i + 1, "max": steps})
            await broadcast("executed", {"node": node_id, "prompt_id": prompt_id, "output": {}})
        await broadcast("execution_success", {"prompt_id": prompt_id})
        history[prompt_id] = {"status": {"status_str": "success", "completed": True, "messages": []}}
    finally:
        queue.remove(prompt_id)
        running.pop(prompt_id, None)


async def system_stats(_):
    return web.json_response({"system": {"os": "nt", "comfyui_version": "fake-0.0"},
                              "devices": [{"index": 0, "name": "Fake GPU", "type": "cuda",
                                           "vram_total": 16 * 2**30, "vram_free": 8 * 2**30}]})


async def object_info(_):
    info = {n: {"input": {}, "output": []} for n in NODES}
    info["KSampler"]["input"] = {"required": {"seed": ["INT"], "cfg": ["FLOAT"], "model": ["MODEL"]}}
    return web.json_response(info)


async def post_prompt(request):
    body = await request.json()
    received.append(body)
    prompt = body["prompt"]
    for node in prompt.values():
        if node.get("class_type") not in NODES:
            return web.json_response({"error": {"type": "invalid_prompt", "message": "Cannot execute because node {} does not exist.".format(node.get("class_type"))}, "node_errors": {}}, status=400)
    for nid, node in prompt.items():
        ckpt = (node.get("inputs") or {}).get("ckpt_name")
        if node.get("class_type") == "NeedsModel" and ckpt != "have.safetensors":
            return web.json_response({
                "error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation"},
                "node_errors": {nid: {"class_type": "NeedsModel", "errors": [{
                    "type": "value_not_in_list", "message": "Value not in list",
                    "details": "ckpt_name: '{}' not in ['have.safetensors']".format(ckpt),
                    "extra_info": {"input_name": "ckpt_name", "received_value": ckpt}}]}}}, status=400)
    pid = body["prompt_id"]
    running[pid] = asyncio.create_task(execute(pid, prompt))
    return web.json_response({"prompt_id": pid, "number": 1, "node_errors": {}})


async def interrupt(request):
    body = await request.json() if request.can_read_body else {}
    pid = body.get("prompt_id")
    interrupted.update([pid] if pid else list(running))
    return web.json_response({})


async def post_queue(_):
    return web.json_response({})


async def get_queue(_):
    return web.json_response({"queue_running": [[0, p] for p in queue], "queue_pending": []})


async def get_history(request):
    pid = request.match_info["pid"]
    return web.json_response({pid: history[pid]} if pid in history else {})


async def free(_):
    frees.append(1)
    return web.json_response({})


async def debug_state(_):
    return web.json_response({"frees": len(frees), "nukomfyms_worker": os.environ.get("NUKOMFYMS_WORKER")})


async def debug_received(_):
    return web.json_response(received)


async def ws_handler(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    sockets.add(ws)
    await ws.send_str(json.dumps({"type": "status", "data": {"sid": request.query.get("clientId")}}))
    try:
        async for _ in ws:
            pass
    finally:
        sockets.discard(ws)
    return ws


app = web.Application()
app.router.add_get("/system_stats", system_stats)
app.router.add_get("/object_info", object_info)
app.router.add_post("/prompt", post_prompt)
app.router.add_post("/interrupt", interrupt)
app.router.add_post("/queue", post_queue)
app.router.add_get("/queue", get_queue)
app.router.add_get("/history/{pid}", get_history)
app.router.add_post("/free", free)
app.router.add_get("/debug/received", debug_received)
app.router.add_get("/debug/state", debug_state)
app.router.add_get("/ws", ws_handler)

if __name__ == "__main__":
    print(f"fake comfy on {args.port}", flush=True)
    web.run_app(app, host="127.0.0.1", port=args.port, print=None)
