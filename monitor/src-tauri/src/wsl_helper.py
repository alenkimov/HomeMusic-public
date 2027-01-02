import concurrent.futures
import http.client
import json
import os
import re
import socket
import sys
import time
import urllib.parse

SOCK = "/var/run/docker.sock"
PROJECT = os.environ.get("HM_PROJECT", "homemusic")
MUSIC_ROOT = os.environ.get("HM_MUSIC_ROOT", "/srv/homemusic")

SERVICE_ORDER = [
    "hub",
    "hub-worker",
    "navidrome",
    "postgres",
    "youtube-pot",
    "embedder",
    "ollama",
    "caddy",
    "tunnel",
    "proxy-bridge",
]

EXIT_CODE_RE = re.compile(r"^exited\s*\((-?\d+)\)", re.IGNORECASE)


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=3.0):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def docker_get(path, timeout=3.0):
    conn = UnixHTTPConnection(SOCK, timeout=timeout)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}: {body[:200]!r}")
        return json.loads(body)
    finally:
        conn.close()


def parse_health(status_text):
    s = (status_text or "").lower()
    if "(healthy)" in s:
        return "healthy"
    if "(unhealthy)" in s:
        return "unhealthy"
    if "(health: starting)" in s:
        return "starting"
    return None


def parse_exit_code(state, status_text):
    if state != "exited" or not status_text:
        return None
    m = EXIT_CODE_RE.match(status_text.strip())
    return int(m.group(1)) if m else None


def read_meminfo():
    info = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    info[parts[0].rstrip(":")] = int(parts[1]) * 1024
    except OSError:
        return None
    total = info.get("MemTotal", 0)
    avail = info.get("MemAvailable", info.get("MemFree", 0))
    cached = info.get("Cached", 0) + info.get("Buffers", 0) + info.get("SReclaimable", 0)
    return {
        "total_bytes": total,
        "used_bytes": max(0, total - avail),
        "cached_bytes": cached,
    }


def read_disk(path):
    if not path or not path.startswith("/"):
        return None
    target = path
    while target != "/" and not os.path.exists(target):
        target = os.path.dirname(target)
    try:
        st = os.statvfs(target)
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        return {
            "path": path,
            "total_bytes": total,
            "free_bytes": free,
            "used_bytes": max(0, total - free),
        }
    except OSError:
        return None


# Previous sample per container for instant delta CPU% and network throughput
PREV = {}
STARTED_AT = {}


def fetch_one_stat(cid):
    try:
        return cid, docker_get(f"/containers/{cid}/stats?stream=false&one-shot=true", timeout=2.5)
    except Exception:
        return cid, None


def service_rank(name):
    try:
        return (0, SERVICE_ORDER.index(name))
    except ValueError:
        return (1, name)


def sample(with_stats):
    now = time.monotonic()
    filt = urllib.parse.quote(json.dumps({"label": [f"com.docker.compose.project={PROJECT}"]}))
    try:
        raw_list = docker_get(f"/containers/json?all=1&filters={filt}", timeout=3.0)
    except Exception as e:
        return {
            "docker_ok": False,
            "error": str(e),
            "containers": [],
            "disk": read_disk(MUSIC_ROOT),
            "linux_mem": read_meminfo(),
        }

    running_ids = [c["Id"] for c in raw_list if c.get("State") == "running"]
    stats_map = {}
    if with_stats and running_ids:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(running_ids))) as pool:
            for cid, data in pool.map(fetch_one_stat, running_ids):
                if data is not None:
                    stats_map[cid] = data

    # Keep PREV clean for vanished containers
    alive_ids = {c["Id"] for c in raw_list}
    for old_id in list(PREV.keys()):
        if old_id not in alive_ids:
            PREV.pop(old_id, None)
            STARTED_AT.pop(old_id, None)

    containers = []
    total_rx_bps = 0.0
    total_tx_bps = 0.0
    total_cpu = 0.0
    total_mem = 0

    for c in raw_list:
        cid = c["Id"]
        labels = c.get("Labels") or {}
        service = labels.get("com.docker.compose.service") or ""
        names = c.get("Names") or []
        name = names[0].lstrip("/") if names else cid[:12]
        if not service:
            service = name
        state = (c.get("State") or "unknown").lower()
        status_text = c.get("Status") or ""
        health = parse_health(status_text)

        cpu_pct = None
        mem_used = None
        mem_limit = None
        net_rx_bps = None
        net_tx_bps = None

        st = stats_map.get(cid)
        if st and state == "running":
            mem_stats = st.get("memory_stats") or {}
            usage = mem_stats.get("usage")
            stats_detail = mem_stats.get("stats") or {}
            inactive = stats_detail.get("inactive_file", stats_detail.get("cache", 0))
            if usage is not None:
                mem_used = max(0, int(usage) - int(inactive))
                total_mem += mem_used
            if mem_stats.get("limit"):
                mem_limit = int(mem_stats["limit"])

            cpu_stats = st.get("cpu_stats") or {}
            cur_cpu = (cpu_stats.get("cpu_usage") or {}).get("total_usage")
            cur_sys = cpu_stats.get("system_cpu_usage")
            online_cpus = cpu_stats.get("online_cpus") or len((cpu_stats.get("cpu_usage") or {}).get("percpu_usage") or []) or 1

            nets = st.get("networks") or {}
            cur_rx = sum(int(v.get("rx_bytes", 0)) for v in nets.values() if isinstance(v, dict))
            cur_tx = sum(int(v.get("tx_bytes", 0)) for v in nets.values() if isinstance(v, dict))

            prev = PREV.get(cid)
            if prev is not None:
                dt = max(0.1, now - prev["t"])
                if cur_cpu is not None and cur_sys is not None and prev["cpu"] is not None and prev["sys"] is not None:
                    d_cpu = cur_cpu - prev["cpu"]
                    d_sys = cur_sys - prev["sys"]
                    if d_cpu >= 0 and d_sys > 0:
                        cpu_pct = round((d_cpu / d_sys) * online_cpus * 100.0, 1)
                        total_cpu += cpu_pct
                    else:
                        cpu_pct = 0.0
                d_rx = cur_rx - prev["rx"]
                d_tx = cur_tx - prev["tx"]
                net_rx_bps = round(max(0.0, d_rx / dt), 1)
                net_tx_bps = round(max(0.0, d_tx / dt), 1)
                total_rx_bps += net_rx_bps
                total_tx_bps += net_tx_bps
            else:
                cpu_pct = 0.0
                net_rx_bps = 0.0
                net_tx_bps = 0.0

            PREV[cid] = {"t": now, "cpu": cur_cpu, "sys": cur_sys, "rx": cur_rx, "tx": cur_tx}
        elif state != "running":
            PREV.pop(cid, None)

        containers.append({
            "id": cid[:12],
            "name": name,
            "service": service,
            "state": state,
            "health": health,
            "status_text": status_text,
            "exit_code": parse_exit_code(state, status_text),
            "cpu_pct": cpu_pct,
            "mem_used_bytes": mem_used,
            "mem_limit_bytes": mem_limit,
            "net_rx_bps": net_rx_bps,
            "net_tx_bps": net_tx_bps,
        })

    containers.sort(key=lambda item: service_rank(item["service"]))
    return {
        "docker_ok": True,
        "error": None,
        "containers": containers,
        "total_cpu_pct": round(total_cpu, 1) if with_stats else None,
        "total_mem_bytes": total_mem if with_stats else None,
        "total_net_rx_bps": round(total_rx_bps, 1) if with_stats else None,
        "total_net_tx_bps": round(total_tx_bps, 1) if with_stats else None,
        "disk": read_disk(MUSIC_ROOT),
        "linux_mem": read_meminfo(),
    }


def main():
    for raw in sys.stdin:
        cmd = raw.strip()
        if not cmd:
            continue
        if cmd == "quit":
            break
        res = sample(with_stats=(cmd == "stats"))
        sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
