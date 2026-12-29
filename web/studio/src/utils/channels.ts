import type { GatewayEntry } from "../types/studio";

export type ServiceCategory = "openssh" | "cloudflare" | "self_hosted";
export type ServiceChannel = "openssh" | "cf_quick" | "cf_workers" | "cf_tunnel" | "self_hosted";

export interface StatusBadge {
  label: string;
  cls: string;
  tip: string;
}

export interface ChannelViewState {
  id: ServiceChannel;
  category: ServiceCategory;
  label: string;
  shortLabel: string;
  enabled: boolean;
  rawStatus: string;
  status: StatusBadge;
  url: string;
  configuredUrl: string;
  error: string;
  progress: string;
}

export interface ResolvedChannels {
  openssh: ChannelViewState;
  cfQuick: ChannelViewState;
  cfWorkers: ChannelViewState;
  cfTunnel: ChannelViewState;
  selfHosted: ChannelViewState;
  cfList: ChannelViewState[];
  cfActiveList: ChannelViewState[];
  cfAnyEnabled: boolean;
  cfAnyReady: boolean;
  cfHeaderBadge: StatusBadge;
  cfDotColor: string;
  byId: Record<ServiceChannel, ChannelViewState>;
}

const ACTIVE_BACKEND_STATES = new Set(["ready", "downloading", "starting", "connecting"]);

export function mapChannelStatus(raw?: string, enabled?: boolean, isPending = false): StatusBadge {
  if (!enabled || raw === "disabled") {
    return { label: "已停止", cls: "", tip: "通道未开启" };
  }
  if (raw === "ready") return { label: "已连通", cls: "badge-ok", tip: "公网 HTTPS 正常可用" };
  if (raw === "downloading") {
    return { label: "下载程序中", cls: "badge-accent", tip: "正在下载通道依赖程序" };
  }
  if (raw === "starting") {
    return { label: "启动中", cls: "badge-warn", tip: "正在启动通道进程" };
  }
  if (raw === "connecting") return { label: "连接中", cls: "badge-warn", tip: "正在建立隧道连接" };
  if (isPending) {
    return {
      label: "启动中",
      cls: "badge-warn",
      tip: "正在下发启动指令，等待守护进程响应…",
    };
  }
  if (raw === "error") return { label: "异常", cls: "badge-danger", tip: "连接失败，请查看日志" };
  return {
    label: "待守护进程接管",
    cls: "badge-warn",
    tip: "配置已开启，但尚未收到后台 daemon 隧道状态上报（本地纯 HTTP 预览模式不会拉起公网隧道）",
  };
}

export function dotColor(rawStatus?: string): string {
  if (rawStatus === "ready") return "var(--ok)";
  if (rawStatus === "downloading") return "var(--accent)";
  if (rawStatus === "starting" || rawStatus === "connecting") return "var(--warn)";
  if (rawStatus === "error") return "var(--danger)";
  return "var(--ink-muted)";
}

export function isTransitionStatus(raw?: string): boolean {
  return raw === "downloading" || raw === "starting";
}

function normalizeRawStatus(raw: string | undefined, enabled: boolean, isPending: boolean): string {
  if (!enabled) return "disabled";
  if (isPending && !ACTIVE_BACKEND_STATES.has(raw || "")) return "starting";
  return raw || "unknown";
}

export function resolveChannels(
  gatewaysMap: Record<string, GatewayEntry | undefined>,
  isPending: (ch: ServiceChannel) => boolean = () => false,
): ResolvedChannels {
  const instEntry = gatewaysMap.instant;
  const wdEntry = gatewaysMap.workers_dev;
  const shEntry = gatewaysMap.self_hosted;
  const isCfTunnelActiveMode = shEntry?.submode === "cloudflare_token";

  const opensshEn = Boolean(instEntry?.enabled) && instEntry?.instant_policy !== "quick_only";
  const srvSub = instEntry?.subchannels?.srv_us;
  const opensshRawIn = srvSub?.status || instEntry?.status;
  const opensshPend = opensshEn && isPending("openssh");
  const openssh: ChannelViewState = {
    id: "openssh",
    category: "openssh",
    label: "OpenSSH 穿透",
    shortLabel: "OpenSSH",
    enabled: opensshEn,
    rawStatus: normalizeRawStatus(opensshRawIn, opensshEn, opensshPend),
    status: mapChannelStatus(opensshRawIn, opensshEn, opensshPend),
    url:
      srvSub?.mcp_url ||
      (opensshEn && instEntry?.mcp_url && !instEntry.mcp_url.includes("trycloudflare")
        ? instEntry.mcp_url
        : ""),
    configuredUrl: srvSub?.public_url || "",
    error: srvSub?.last_error || "",
    progress: srvSub?.progress_message || instEntry?.progress_message || "",
  };

  const cfQuickEn =
    Boolean(instEntry?.enabled) &&
    (instEntry?.instant_policy === "quick_only" || Boolean(instEntry?.trycloudflare_backup));
  const cfSub = instEntry?.subchannels?.trycloudflare;
  const cfQuickRawIn = cfSub?.status || (cfQuickEn ? instEntry?.status : "disabled");
  const cfQuickPend = cfQuickEn && isPending("cf_quick");
  const cfQuick: ChannelViewState = {
    id: "cf_quick",
    category: "cloudflare",
    label: "Cloudflare 临时穿透",
    shortLabel: "临时穿透",
    enabled: cfQuickEn,
    rawStatus: normalizeRawStatus(cfQuickRawIn, cfQuickEn, cfQuickPend),
    status: mapChannelStatus(cfQuickRawIn, cfQuickEn, cfQuickPend),
    url:
      cfSub?.mcp_url ||
      (cfQuickEn && instEntry?.mcp_url?.includes("trycloudflare") ? instEntry.mcp_url : ""),
    configuredUrl: cfSub?.public_url || "",
    error: cfSub?.last_error || "",
    progress:
      cfSub?.progress_message ||
      (cfQuickEn && instEntry?.instant_policy === "quick_only"
        ? instEntry?.progress_message || ""
        : ""),
  };

  const cfWorkersEn = Boolean(wdEntry?.enabled);
  const cfWorkersRawIn = wdEntry?.status;
  const cfWorkersPend = cfWorkersEn && isPending("cf_workers");
  const cfWorkers: ChannelViewState = {
    id: "cf_workers",
    category: "cloudflare",
    label: "Cloudflare 固定网关",
    shortLabel: "固定网关",
    enabled: cfWorkersEn,
    rawStatus: normalizeRawStatus(cfWorkersRawIn, cfWorkersEn, cfWorkersPend),
    status: mapChannelStatus(cfWorkersRawIn, cfWorkersEn, cfWorkersPend),
    url: wdEntry?.mcp_url || "",
    configuredUrl: wdEntry?.configured_url || "",
    error: wdEntry?.last_error || "",
    progress: wdEntry?.progress_message || "",
  };

  const cfTunnelEn = Boolean(shEntry?.enabled) && isCfTunnelActiveMode;
  const cfTunnelRawIn = cfTunnelEn ? shEntry?.status : "disabled";
  const cfTunnelPend = cfTunnelEn && isPending("cf_tunnel");
  const cfTunnel: ChannelViewState = {
    id: "cf_tunnel",
    category: "cloudflare",
    label: "Cloudflare 域名 Tunnel",
    shortLabel: "域名 Tunnel",
    enabled: cfTunnelEn,
    rawStatus: normalizeRawStatus(cfTunnelRawIn, cfTunnelEn, cfTunnelPend),
    status: mapChannelStatus(cfTunnelRawIn, cfTunnelEn, cfTunnelPend),
    url: cfTunnelEn ? shEntry?.mcp_url || "" : "",
    configuredUrl: cfTunnelEn ? shEntry?.configured_url || "" : "",
    error: cfTunnelEn ? shEntry?.last_error || "" : "",
    progress: cfTunnelEn ? shEntry?.progress_message || "" : "",
  };

  const selfEn = Boolean(shEntry?.enabled) && !isCfTunnelActiveMode;
  const selfRawIn = selfEn ? shEntry?.status : "disabled";
  const selfPend = selfEn && isPending("self_hosted");
  const selfCfgRaw = !isCfTunnelActiveMode ? shEntry?.configured_url || "" : "";
  const selfHosted: ChannelViewState = {
    id: "self_hosted",
    category: "self_hosted",
    label: "自有服务",
    shortLabel: "自有服务",
    enabled: selfEn,
    rawStatus: normalizeRawStatus(selfRawIn, selfEn, selfPend),
    status: mapChannelStatus(selfRawIn, selfEn, selfPend),
    url: selfEn ? shEntry?.mcp_url || "" : "",
    configuredUrl:
      selfCfgRaw && !selfCfgRaw.includes(".srv.us") && !selfCfgRaw.includes("trycloudflare.com")
        ? selfCfgRaw
        : "",
    error: selfEn ? shEntry?.last_error || "" : "",
    progress: selfEn ? shEntry?.progress_message || "" : "",
  };

  const cfList = [cfQuick, cfWorkers, cfTunnel];
  const cfActiveList = cfList.filter((s) => s.enabled);
  const cfAnyEnabled = cfActiveList.length > 0;
  const cfAnyReady = cfActiveList.some((s) => s.rawStatus === "ready");

  let cfHeaderBadge: StatusBadge;
  let cfDot = "var(--ink-muted)";
  if (cfActiveList.some((s) => s.rawStatus === "downloading")) {
    cfHeaderBadge = { label: "下载程序中", cls: "badge-accent", tip: "Cloudflare 组件下载中" };
    cfDot = "var(--accent)";
  } else if (cfActiveList.some((s) => s.rawStatus === "starting")) {
    cfHeaderBadge = { label: "启动中", cls: "badge-warn", tip: "Cloudflare 通道启动中" };
    cfDot = "var(--warn)";
  } else {
    const readyCount = cfActiveList.filter((s) => s.rawStatus === "ready").length;
    const connectingCount = cfActiveList.filter((s) => s.rawStatus === "connecting").length;
    if (readyCount > 0) {
      cfHeaderBadge = {
        label: connectingCount > 0 ? `${readyCount} 项已连通 · 连接中` : `${readyCount} 项已连通`,
        cls: "badge-ok",
        tip: "Cloudflare 通道已连通",
      };
      cfDot = "var(--ok)";
    } else if (connectingCount > 0) {
      cfHeaderBadge = { label: "连接中", cls: "badge-warn", tip: "正在建立 Cloudflare 隧道" };
      cfDot = "var(--warn)";
    } else if (cfActiveList.some((s) => s.rawStatus === "error")) {
      cfHeaderBadge = { label: "异常", cls: "badge-danger", tip: "Cloudflare 通道异常" };
      cfDot = "var(--danger)";
    } else if (cfAnyEnabled) {
      cfHeaderBadge = { label: "启动中", cls: "badge-warn", tip: "等待守护进程上报状态" };
      cfDot = "var(--warn)";
    } else {
      cfHeaderBadge = { label: "未开启", cls: "", tip: "尚未开启任何 Cloudflare 通道" };
      cfDot = "var(--ink-muted)";
    }
  }

  return {
    openssh,
    cfQuick,
    cfWorkers,
    cfTunnel,
    selfHosted,
    cfList,
    cfActiveList,
    cfAnyEnabled,
    cfAnyReady,
    cfHeaderBadge,
    cfDotColor: cfDot,
    byId: {
      openssh,
      cf_quick: cfQuick,
      cf_workers: cfWorkers,
      cf_tunnel: cfTunnel,
      self_hosted: selfHosted,
    },
  };
}
