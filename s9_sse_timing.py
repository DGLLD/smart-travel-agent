"""
S9 SSE 流式延迟实测计时脚本

用法：
  1. 启动 Flask：python app.py（真实链路，.env 为 S8.5 实配 FAST=qwen4-35b-a3b / STRONG=deepseek-reasoner）
  2. 预热请求（不计入数字）：脚本自动跑
  3. 正式计时：python s9_sse_timing.py

输出：每条请求两个原始数字——
  - 首个 processing 帧到达时延（ms）
  - done 帧总时延（ms）

编码纪律：
  - URL 中文参数预先百分号编码（同 spec §3.1 encodeURIComponent），本脚本用 urllib.parse.quote
  - 帧证据由本脚本 tee 写入 s9_sse_frames_*.txt（UTF-8）

真实链路：不接受 Mock 模式。done 帧总时延包含真实 LLM（FAST=qwen4-35b-a3b / STRONG=deepseek-reasoner）生成耗时。
首个 processing 帧时延与 LLM 无关。

超时机制（Windows 兼容版）：
  原 select + 监控线程方案在 Windows 上 select 不支持 pipe → 抛 OSError 被 except 吞掉 → 静默失败。
  改为：daemon 读线程阻塞 read(1) 逐字节 put 进 queue.Queue，EOF/异常 put 哨兵 None 后退出。
  主循环 q.get(timeout=0.5) 收字节——每次醒来先查累计耗时 >300s → proc.kill() + 置超时标记 + break。
  300s 硬上限（S9 裁决修正 1 定值）。
"""
from __future__ import annotations
import json
import queue
import subprocess
import sys
import threading
import time
import urllib.parse

BASE = "http://127.0.0.1:5000/api/stream"
DONE_TIMEOUT_SEC = 300  # done 帧硬超时上限（S9 裁决修正 1 定值）

# ===== 3 条正式请求（裁决 B 预热后测量） =====
REQUESTS = [
    # SSE-1: 杭州→成都 days=5 people=2 budget=8000
    {"origin": "杭州", "destination": "成都", "days": "5", "people": "2", "total_budget": "8000"},
    # SSE-2: 杭州→北京 days=3 people=1 budget=5000
    {"origin": "杭州", "destination": "北京", "days": "3", "people": "1", "total_budget": "5000"},
    # SSE-3: 杭州→西安 days=4 people=2 budget=10000
    {"origin": "杭州", "destination": "西安", "days": "4", "people": "2", "total_budget": "10000"},
]

# ===== 预热请求（不计入数字） =====
WARMUP = {"origin": "杭州", "destination": "成都", "days": "3", "people": "1", "total_budget": "5000"}


def _encode_url(params: dict) -> str:
    """预编码 URL（同 spec §3.1 encodeURIComponent）。"""
    qs = "&".join(f"{k}={urllib.parse.quote(v, safe='')}" for k, v in params.items())
    return f"{BASE}?{qs}"


def _time_sse(url: str, label: str, save_frames: str | None = None) -> dict:
    """subprocess 调 curl.exe -N，逐帧打时间戳。

    架构（裁决 5 重写版）：
      curl.exe stdout → daemon 读线程（阻塞 read(1)）→ queue.Queue → 主循环
      主循环：q.get(timeout=0.5) 收字节，累计耗时 >300s → proc.kill() → break
      帧证据 tee：主循环累积所有收到的原始字节，请求结束时 open(save, "wb") 写入

    返回 dict:
      {
        "label": str,
        "url": str,
        "first_processing_ms": int | None,
        "done_ms": int | None,
        "first_key": str,
        "frames_total": int,
        "error": str | None,
      }
    """
    result = {
        "label": label,
        "url": url,
        "first_processing_ms": None,
        "done_ms": None,
        "first_key": "",
        "frames_total": 0,
        "error": None,
    }

    # 删 -o / save_arg：curl stdout 不被文件吞掉，全由脚本读入
    cmd = ["curl.exe", "-sN", "-H", "X-Accel-Buffering: no", url]

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
    except FileNotFoundError:
        result["error"] = "curl.exe 未找到"
        return result

    result["start_ms"] = int(time.time() * 1000)

    # === 读线程 + 队列 ===
    byte_q: queue.Queue = queue.Queue()

    def _reader_thread():
        """daemon 线程：阻塞 read(1) 逐字节 put 进队列；EOF/异常 put 哨兵 None。"""
        try:
            while True:
                byte = proc.stdout.read(1)
                if not byte:
                    # EOF：curl 正常退出
                    byte_q.put(None)
                    break
                byte_q.put(byte)
        except (BrokenPipeError, OSError, ValueError):
            # pipe 关闭（被 kill）
            byte_q.put(None)
        except Exception:
            byte_q.put(None)

    reader = threading.Thread(target=_reader_thread, daemon=True)
    reader.start()

    # === 主循环 ===
    t0 = time.time()
    buffer = b""
    all_bytes = bytearray()
    timed_out = False
    pipe_closed = False

    try:
        while True:
            # 每次醒来先查累计耗时（300s 硬上限）
            elapsed = time.time() - t0
            if elapsed > DONE_TIMEOUT_SEC:
                timed_out = True
                try:
                    proc.kill()
                except OSError:
                    pass
                break

            try:
                item = byte_q.get(timeout=0.5)
            except queue.Empty:
                # 0.5s 内无字节，循环回头检查耗时
                continue

            if item is None:
                # 读线程结束（EOF 或异常）
                pipe_closed = True
                break

            # 收到一个字节（item 是 bytes，用 += 而不是 bytearray.append——append 要 int）
            all_bytes += item
            buffer += item

            # SSE 帧分隔：两个 \n\n
            while b"\n\n" in buffer:
                frame_raw, buffer = buffer.split(b"\n\n", 1)
                frame_text = frame_raw.decode("utf-8", errors="replace").strip()

                if not frame_text.startswith("data:"):
                    continue

                frame_json = frame_text[5:].strip()
                try:
                    frame = json.loads(frame_json)
                except json.JSONDecodeError:
                    continue

                result["frames_total"] += 1
                elapsed_ms = int((time.time() - t0) * 1000)

                status = frame.get("status", "")
                key = frame.get("key", "")

                if status == "processing" and result["first_processing_ms"] is None:
                    result["first_processing_ms"] = elapsed_ms
                    result["first_key"] = key

                if status == "result" and key == "done":
                    result["done_ms"] = elapsed_ms

    except Exception as e:
        result["error"] = f"读取异常: {e}"
    finally:
        # 清理
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
        reader.join(timeout=2)
        try:
            proc.stdout.close()
            proc.stderr.close()
        except Exception:
            pass

    # 超时标记（主循环 kill 之后 finally 清理之前置位）
    if timed_out:
        result["error"] = f"curl 超时（>{DONE_TIMEOUT_SEC}s，允许人工重跑该条）"

    # === tee 写入帧证据（请求结束时一次性写） ===
    if save_frames and all_bytes:
        with open(save_frames, "wb") as f:
            f.write(bytes(all_bytes))

    return result


def main():
    # 裁决 5.3：GBK 控制台 emoji 崩溃保险
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    print("=" * 72)
    print("S9 SSE 流式延迟实测（真实链路）")
    print(f"FAST=qwen4-35b-a3b@DashScope / STRONG=deepseek-reasoner")
    print(f"超时上限={DONE_TIMEOUT_SEC}s（读线程+队列，Windows 兼容）")
    print("=" * 72)

    # === 预热（不计入数字） ===
    warm_url = _encode_url(WARMUP)
    print(f"\n[预热] 不计入数字 — 完成 BGE-M3 + reranker 懒加载...")
    warm = _time_sse(warm_url, "WARMUP")
    if warm["error"]:
        print(f"  ⚠️ 预热失败: {warm['error']}")
    else:
        print(f"  ✅ 预热完成  frames={warm['frames_total']}  done={warm['done_ms']}ms")

    # === 3 条正式请求 ===
    all_results = []
    for i, params in enumerate(REQUESTS, start=1):
        url = _encode_url(params)
        save = f"s9_sse_frames_sse{i}.txt"
        label = f"SSE-{i} {params['origin']}→{params['destination']} d={params['days']} p={params['people']} b={params['total_budget']}"

        print(f"\n[{label}]")
        result = _time_sse(url, label, save_frames=save)
        all_results.append(result)

        if result["error"]:
            print(f"  ❌ 错误: {result['error']}")
            print(f"  frames_total={result['frames_total']}")
            continue

        print(f"  URL  已编码: {url}")
        print(f"  帧总数:     {result['frames_total']}")
        print(f"  首帧 key:   {result['first_key']}")
        print(f"  首帧 processing 时延: {result['first_processing_ms']} ms  ← 与 LLM 无关")
        print(f"  done 帧总时延:        {result['done_ms']} ms  ← 含真实 LLM 生成耗时")
        print(f"  证据文件:   {save}（脚本 tee 写入 UTF-8）")

    # === 汇总（逐条原始数字，不做均值/中位数） ===
    print("\n" + "=" * 72)
    print("S9 SSE 延迟实测原始数字（逐条，禁止均值/中位数）")
    print("=" * 72)
    print(f"{'请求':<18} | {'首帧processing(ms)':>20} | {'done总时延(ms)':>16} | {'状态':>10}")
    print("-" * 70)

    for r in all_results:
        first = str(r["first_processing_ms"]) if r["first_processing_ms"] is not None else "N/A"
        done = str(r["done_ms"]) if r["done_ms"] is not None else "N/A"
        status = "FAIL" if r["error"] else "OK"
        label_short = r["label"].split(" ")[0] + " " + r["label"].split(" ")[1]
        print(f"{label_short:<18} | {first:>20} | {done:>16} | {status:>10}")

    print("=" * 72)
    print(f"\n预热事实：正式测量前已跑 1 次预热请求完成 BGE-M3 + reranker 首次懒加载。")
    print(f"  BGE-M3 init+warmup ≈ 11s / reranker load ≈ 4-18s（生产实测）")
    print(f"  预热不计入延迟数字，后续请求走快速路径。")
    print(f"\ndone 帧总时延包含真实 LLM（FAST=qwen4-35b-a3b / STRONG=deepseek-reasoner）生成耗时。")
    print(f"首个 processing 帧时延与 LLM 无关。")

    # 写权威落盘
    out_txt = "s9_sse_latency.txt"
    out_json = "s9_sse_latency.json"

    with open(out_txt, "w", encoding="utf-8") as f:
        f.write("S9 SSE 流式延迟实测原始数字（逐条，禁止均值/中位数）\n")
        f.write(f"真实链路：python app.py，FAST=qwen4-35b-a3b@DashScope / STRONG=deepseek-reasoner\n")
        f.write(f"预热事实：正式测量前已跑 1 次预热请求完成 BGE-M3 + reranker 首次懒加载（不计入数字）\n")
        f.write(f"done 帧总时延包含真实 LLM 生成耗时；首个 processing 帧时延与 LLM 无关\n")
        f.write(f"超时上限：{DONE_TIMEOUT_SEC}s；超时/异常该条标记 FAIL，允许人工重跑该条\n")
        f.write(f"超时机制：读线程+队列（Windows 兼容），主循环每次 q.get(timeout=0.5) 醒来检查累计耗时\n")
        f.write(f"帧证据来源：s9_sse_frames_*.txt 由 s9_sse_timing.py tee 写入\n\n")
        f.write(f"{'请求':<18} | {'首帧processing(ms)':>20} | {'done总时延(ms)':>16} | {'状态':>10} | {'首帧key':<12} | {'帧总数':>8}\n")
        f.write("-" * 90 + "\n")
        for r in all_results:
            first = str(r["first_processing_ms"]) if r["first_processing_ms"] is not None else "N/A"
            done = str(r["done_ms"]) if r["done_ms"] is not None else "N/A"
            status = "FAIL" if r["error"] else "OK"
            label_short = r["label"].split(" ")[0] + " " + r["label"].split(" ")[1]
            f.write(f"{label_short:<18} | {first:>20} | {done:>16} | {status:>10} | {r['first_key']:<12} | {r['frames_total']:>8}\n")
            if r["error"]:
                f.write(f"  ⚠️ 错误: {r['error']}\n")
        f.write("-" * 90 + "\n")

    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(all_results, f, ensure_ascii=False, indent=2)

    print(f"\n→ 权威落盘 .txt: {out_txt}（UTF-8，人工可读）")
    print(f"→ 机器可读 .json: {out_json}（可选）")


if __name__ == "__main__":
    main()
