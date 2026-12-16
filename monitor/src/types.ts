export interface ContainerInfo {
  id: string;
  name: string;
  service: string;
  state: string;
  health: string | null;
  status_text: string;
  cpu_pct: number | null;
  mem_used_bytes: number | null;
  mem_limit_bytes: number | null;
  net_rx_bps: number | null;
  net_tx_bps: number | null;
}

export interface DiskInfo {
  path: string;
  total_bytes: number;
  free_bytes: number;
  used_bytes: number;
}

export interface LinuxMemInfo {
  total_bytes: number;
  used_bytes: number;
  cached_bytes: number;
}

export interface GpuInfo {
  name: string;
  util_pct: number;
  vram_used_mb: number;
  vram_total_mb: number;
  temp_c: number | null;
}

export interface BackgroundPolicyInfo {
  mode: 'gentle_24_7' | 'scheduled' | string;
  start_hour: number;
  end_hour: number;
  active_now: boolean;
  timezone: string;
  note: string | null;
}

export interface NowPlayingInfo {
  playing: boolean;
  title: string;
  artist: string;
  album: string | null;
  position_s: number;
  duration_s: number | null;
  started_at_ms: number | null;
  ends_at_ms: number | null;
}

export interface HubSummary {
  ok: boolean;
  navidrome: boolean;
  active_downloads: number | null;
  review_downloads: number | null;
  background_policy: BackgroundPolicyInfo | null;
  web_build: string | null;
  now_playing: NowPlayingInfo | null;
}

export interface MonitorSnapshot {
  timestamp_ms: number;
  wsl_running: boolean;
  docker_ok: boolean;
  error: string | null;
  status: 'ok' | 'warn' | 'error' | 'off';
  containers: ContainerInfo[];
  running_count: number;
  total_count: number;
  total_cpu_pct: number | null;
  total_mem_bytes: number | null;
  total_net_rx_bps: number | null;
  total_net_tx_bps: number | null;
  vmmem_bytes: number;
  host_ram_total_bytes: number;
  linux_mem: LinuxMemInfo | null;
  disk: DiskInfo | null;
  gpu: GpuInfo | null;
  hub: HubSummary | null;
  disk_low: boolean;
}

export interface MonitorSettings {
  wsl_distro: string;
  disk_warn_gb: number;
  hub_url: string;
  navidrome_url: string;
  project_dir: string;
  music_root: string;
  discord_rpc_enabled: boolean;
  discord_client_id: string;
}
