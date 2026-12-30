export type SafetyMode = "readonly" | "edit_only" | "full_dev" | "full_power";
export type MainTab = "dashboard" | "settings";
export type SettingsCategory =
  | "gateways"
  | "auth"
  | "security"
  | "runtime"
  | "agent"
  | "system";

export interface EnvLockInfo {
  env_var?: string;
  reason?: string;
}

export interface SubchannelInfo {
  label?: string;
  role?: "primary" | "backup" | string;
  enabled?: boolean;
  status?: string;
  public_url?: string;
  mcp_url?: string;
  readonly_mcp_url?: string;
  last_error?: string;
  progress_message?: string;
}

export interface GatewayEntry {
  gateway_id: string;
  label_zh?: string;
  enabled: boolean;
  submode?: string;
  effective_mode?: string;
  status?: string;
  status_label_zh?: string;
  observed_state?: string;
  public_https_ready?: boolean;
  public_url?: string;
  configured_url?: string;
  mcp_url?: string;
  readonly_mcp_url?: string;
  mcp_readonly_url?: string;
  chatgpt_mcp_url?: string;
  skill_url?: string;
  srvus_fixed_active?: boolean;
  instant_fallback_active?: boolean;
  public_gateway_online?: boolean;
  consecutive_failures?: number;
  last_error?: string;
  progress_message?: string;
  instant_policy?: "auto" | "srv_us_only" | "quick_only" | string;
  trycloudflare_backup?: boolean;
  subchannels?: Record<string, SubchannelInfo>;
}

export interface AuthorizedSession {
  client_id: string;
  client_name?: string;
  platform?: string;
  token_kind?: string;
  readonly?: boolean;
  temporary_session?: boolean;
  scope_label?: string;
  scopes?: string[];
  active_access_count?: number;
  active_refresh_count?: number;
  earliest_expiry?: number;
  latest_expiry?: number;
  expires_at_text?: string;
}

export interface ConnectionState {
  connector_name?: string;
  state_revision?: string | number;
  pat_count?: number;
  env_locks?: Record<string, EnvLockInfo>;
  gateways?: Record<string, GatewayEntry>;
  selected_gateway?: string;
  user_selected_gateway?: string;
  display_gateway_id?: string;
  enabled_gateway_ids?: string[];
  ready_gateway_ids?: string[];
  tunnel_mode?: string;
  effective_tunnel_mode?: string;
  tunnel_mode_label?: string;
  public_https_ready?: boolean;
  is_loopback_url?: boolean;
  public_url?: string;
  public_base?: string;
  workers_dev_url?: string;
  workers_deployed?: boolean;
  workers_dev_custom_domain?: string;
  workers_dev_subdomain?: string;
  vps_hub_url?: string;
  vps_ssh?: string;
  vps_remote_port?: number;
  vps_ssh_port?: number;
  vps_identity_file?: string;
  mcp_url?: string;
  mcp_readonly_url?: string;
  readonly_mcp_url?: string;
  skill_url?: string;
  cloudflare_token_template_url?: string;
  srvus_fixed_active?: boolean;
  instant_fallback_active?: boolean;
  public_gateway_online?: boolean;
  node_id?: string;
  tunnel_token_configured?: boolean;
  tunnel_connecting?: boolean;
  tunnel_error?: string;
  reboot_notice?: string;
  connection_password?: string;
  connection_password_masked?: string;
  has_saved_password?: boolean;
  endpoint_secret_enabled?: boolean;
  endpoint_secret_masked?: string;
  plaintext_password_wiped?: boolean;
  pair_code?: string;
  consent_pair_code?: string;
  dynamic_pair_code?: string;
  authorized_sessions_count?: number;
  authorized_sessions?: AuthorizedSession[];
  keep_awake?: boolean;
  tray_enabled?: boolean;
  reset_l4_on_reboot?: boolean;
  autostart_enabled?: boolean;
  autostart_notice?: string;
}

export interface PythonCandidate {
  path: string;
  label?: string;
  version?: string;
  source?: string;
}

export interface WorkspacesState {
  primary?: string;
  roots?: string[];
  readonly_roots?: string[];
  readonly_workspace_roots?: string[];
  access_modes?: Record<string, "readwrite" | "readonly" | string>;
  python_path?: string;
  python_candidates?: Array<string | PythonCandidate>;
}

export interface CoreToolItem {
  base: string;
  title?: string;
  category?: string;
  band?: string;
  description?: string;
  enabled: boolean;
  user_disabled?: boolean;
  tier_disabled?: boolean;
}

export interface SafetyModeItem {
  code: SafetyMode;
  tier_key?: string;
  label: string;
  active: boolean;
}

export interface MindboardPolicy {
  mode: "off" | "solo" | "collab";
  isolation: "per_workspace" | "global";
  session_id_policy: "auto" | "nudge" | "required_fast" | "strict";
  new_session_permission?: "inherit" | "readonly" | "deny";
  instructions_mode: "off" | "on_demand" | "proactive";
  piggyback_mode: "all_tools" | "mindboard_only" | "off";
  max_piggyback_chars: number;
  readonly_allow_post: boolean;
  scope_guard: "record_only" | "lock_initial";
}

export interface ToolsCenter {
  core_count?: number;
  active_total_count?: number;
  core_tools?: CoreToolItem[];
  safety_modes?: SafetyModeItem[];
  pack_browser?: boolean;
  pack_desktop?: boolean;
  confirm_popups?: boolean;
  web_compat_mode?: boolean;
  scan_host_global_skills?: boolean;
  redact_project_secrets?: boolean;
  project_rules_mode?: "hint" | "auto" | "off";
  auto_inject_project_rules?: boolean;
  mindboard_policy?: Partial<MindboardPolicy>;
  allow_loopback_dev?: boolean;
  protect_dotenv_files?: boolean;
  protect_host_credentials?: boolean;
  block_destructive_commands?: boolean;
  enable_sandbox_hook?: boolean;
  tool_prefix?: string;
  disabled_tools?: string[];
  disabled_tools_count?: number;
  enabled_tools?: string[];
  tray_enabled?: boolean;
  reset_l4_on_reboot?: boolean;
  readonly_locked?: boolean;
  exec_locked?: boolean;
  skill_preview?: string;
  skill_markdown?: string;
}

export interface TaskJob {
  job_id: string;
  command?: string;
  cwd?: string;
  status?: string;
  running?: boolean;
  pid?: number;
  exit_code?: number | null;
  started_at?: string;
  elapsed_sec?: number;
  log_tail?: string;
  stdout_tail?: string;
  stderr_tail?: string;
}

export interface SnapshotItem {
  path: string;
  op?: string;
  latest_at?: string;
  count?: number;
  existed_before?: boolean;
}

export interface SnapshotDiffResult {
  path?: string;
  file_name?: string;
  op?: string;
  existed_before?: boolean;
  after_exists?: boolean;
  is_binary?: boolean;
  before_bytes?: number;
  after_bytes?: number;
  latest_at?: string;
  added_lines?: number;
  removed_lines?: number;
  diff_text?: string;
  before_preview?: string;
  after_preview?: string;
}

export interface TrashItem {
  trash_id: string;
  original_path?: string;
  path?: string;
  trashed_at?: string;
  size_bytes?: number;
}

export interface AuditEventItem {
  call_id?: string;
  time_text?: string;
  tool?: string;
  title_zh?: string;
  caller?: string;
  ok?: boolean;
  blocked?: boolean;
  status_label?: string;
  duration_ms?: number;
  target_path?: string;
  error?: string;
}

export interface RecoveryData {
  snapshots?: SnapshotItem[];
  trash_items?: TrashItem[];
  audit_events?: AuditEventItem[];
}

export interface SkillItem {
  name: string;
  title?: string;
  description?: string;
  enabled?: boolean;
  source_scope?: string;
  scope_label?: string;
  source_dir?: string;
  path?: string;
  verdict?: string;
  install_ref?: string;
  host_label?: string;
  host_id?: string;
  trash_id?: string;
  removed_at_local?: string;
  trashed_at_local?: string;
}

export interface SkillHostInfo {
  host_id: string;
  label: string;
  path?: string;
  exists?: boolean;
  writable?: boolean;
}

export interface SkillsState {
  count?: number;
  total_all_count?: number;
  matched_count?: number;
  is_filtered?: boolean;
  enabled_count?: number;
  disabled_count?: number;
  managed_store?: string;
  checked_dirs?: string[];
  existing_dirs?: string[];
  hosts?: SkillHostInfo[];
  items?: SkillItem[];
}

export interface EnvStatus {
  host_env_loaded?: boolean;
  host_env_count?: number;
  host_env_source?: string;
  host_env_shell?: string;
  host_env_loaded_at?: string;
  host_env_duration_ms?: number;
  host_env_error?: string;
  auto_refresh_interval_sec?: number;
  custom_env_file?: string;
  custom_env_exists?: boolean;
  custom_env_count?: number;
  custom_env_keys?: string[];
  custom_env_updated_at?: string;
  custom_env_error?: string;
}

export interface CustomEnvData {
  ok?: boolean;
  file?: string;
  exists?: boolean;
  count?: number;
  keys?: string[];
  vars?: Record<string, string>;
  updated_at?: string;
  error?: string;
}

export interface PendingConsent {
  ticket_ref: string;
  client_name?: string;
  redirect_host?: string;
  pair_code?: string;
  scopes?: string[];
  expires_at?: number;
  is_readonly_resource?: boolean;
  selected_scope?: string;
  selected_ttl?: string;
}

export interface StudioState {
  ok?: boolean;
  studio_version?: string;
  product_version?: string;
  locked?: boolean;
  unlocked?: boolean;
  is_loopback?: boolean;
  csrf_token?: string;
  device_label?: string;
  port?: number;
  node_id?: string;
  tool_prefix?: string;
  instance_id?: string;
  state_revision?: string | number;
  status_kind?: string;
  status_text?: string;
  safety_mode?: SafetyMode;
  safety_mode_label?: string;
  restrict_to_workspace?: boolean;
  web_compat_mode?: boolean;
  allow_loopback_dev?: boolean;
  protect_dotenv_files?: boolean;
  protect_host_credentials?: boolean;
  block_destructive_commands?: boolean;
  enable_sandbox_hook?: boolean;
  tray_enabled?: boolean;
  reset_l4_on_reboot?: boolean;
  redact_project_secrets?: boolean;
  scan_host_global_skills?: boolean;
  project_rules_mode?: "hint" | "auto" | "off";
  auto_inject_project_rules?: boolean;
  project_rules_state?: Record<string, unknown>;
  mindboard_policy?: Partial<MindboardPolicy>;
  gateways?: Record<string, GatewayEntry>;
  selected_gateway?: string;
  display_gateway_id?: string;
  enabled_gateway_ids?: string[];
  ready_gateway_ids?: string[];
  public_https_ready?: boolean;
  mcp_url?: string;
  mcp_readonly_url?: string;
  readonly_mcp_url?: string;
  dynamic_pair_code?: string;
  consent_pair_code?: string;
  cloudflare_token_template_url?: string;
  srvus_fixed_active?: boolean;
  instant_fallback_active?: boolean;
  effective_tunnel_mode?: string;
  public_gateway_online?: boolean;
  tunnel_connecting?: boolean;
  tunnel_error?: string;
  pat_count?: number;
  env_locks?: Record<string, EnvLockInfo>;
  authorized_sessions_count?: number;
  authorized_sessions?: AuthorizedSession[];
  readonly_workspace_roots?: string[];
  last_update_status?: Record<string, unknown>;
  connection?: ConnectionState;
  workspaces?: WorkspacesState;
  tools_center?: ToolsCenter;
  tasks?: { jobs?: TaskJob[]; running_count?: number };
  recovery?: RecoveryData;
  skills?: SkillsState;
  env_status?: EnvStatus;
  flash_notice?: string;
  flash_error?: string;
  message?: string;
  error?: string;
  error_code?: string;
  need_unlock?: boolean;
}

export interface PollPayload {
  ok?: boolean;
  locked?: boolean;
  state_revision?: string | number;
  pat_count?: number;
  env_locks?: Record<string, EnvLockInfo>;
  consent_pair_code?: string;
  pair_code?: string;
  dynamic_pair_code?: string;
  pending_consents?: PendingConsent[];
  authorized_sessions_count?: number;
  authorized_sessions?: AuthorizedSession[];
  status_kind?: string;
  status_text?: string;
  safety_mode?: SafetyMode;
  safety_mode_label?: string;
  restrict_to_workspace?: boolean;
  enable_sandbox_hook?: boolean;
  mindboard_policy?: Partial<MindboardPolicy>;
  gateways?: Record<string, GatewayEntry>;
  selected_gateway?: string;
  user_selected_gateway?: string;
  display_gateway_id?: string;
  enabled_gateway_ids?: string[];
  ready_gateway_ids?: string[];
  tunnel_mode?: string;
  effective_tunnel_mode?: string;
  public_https_ready?: boolean;
  is_loopback_url?: boolean;
  public_url?: string;
  mcp_url?: string;
  mcp_readonly_url?: string;
  readonly_mcp_url?: string;
  endpoint_secret_enabled?: boolean;
  skill_url?: string;
  srvus_fixed_active?: boolean;
  instant_fallback_active?: boolean;
  public_gateway_online?: boolean;
  reboot_notice?: string;
  tunnel_connecting?: boolean;
  tunnel_error?: string;
  running_tasks_count?: number;
}

export interface ToastItem {
  id: number;
  message: string;
  kind: "ok" | "error" | "info";
}

export type ApiResponse<T = Record<string, unknown>> = T & {
  ok?: boolean;
  message?: string;
  error?: string;
  error_code?: string;
  need_unlock?: boolean;
  _httpStatus?: number;
};

export type ConnCheckStatus =
  | "ok"
  | "warn"
  | "error"
  | "connecting"
  | "disabled"
  | "skipped"
  | string;

export interface ConnCheckLocalService {
  status: ConnCheckStatus;
  ok?: boolean;
  port?: number;
  latency_ms?: number | null;
  version?: string;
  tool_count?: number;
  no_proxy_ok?: boolean;
  error_code?: string;
  message_zh?: string;
  message_en?: string;
}

export interface ConnCheckProxyDeps {
  status: ConnCheckStatus;
  proxy_configured?: boolean;
  proxy_endpoint?: string;
  proxy_reachable?: boolean | null;
  latency_ms?: number | null;
  ssh_available?: boolean;
  cloudflared_available?: boolean;
  error_code?: string;
  message_zh?: string;
  message_en?: string;
}

export interface ConnCheckGatewayLeg {
  attempted?: boolean;
  ok?: boolean;
  http_status?: number;
  latency_ms?: number | null;
  error_code?: string;
}

export interface ConnCheckGatewayItem {
  gateway_id: string;
  label_zh?: string;
  label_en?: string;
  enabled?: boolean;
  submode?: string;
  status: ConnCheckStatus;
  masked_url?: string;
  via_proxy?: ConnCheckGatewayLeg;
  direct?: ConnCheckGatewayLeg;
  latency_ms?: number | null;
  error_code?: string;
  message_zh?: string;
  message_en?: string;
}

export interface ConnCheckProtocolItem {
  gateway_id: string;
  masked_url?: string;
  status: ConnCheckStatus;
  error_code?: string;
  oauth_metadata_ok?: boolean;
  oauth_http_status?: number;
  oauth_latency_ms?: number | null;
  mcp_auth_gate_ok?: boolean;
  mcp_http_status?: number;
  mcp_latency_ms?: number | null;
  message_zh?: string;
  message_en?: string;
}

export interface ConnCheckMcpProtocol {
  status: ConnCheckStatus;
  message_zh?: string;
  message_en?: string;
  items?: ConnCheckProtocolItem[];
}

export interface ConnectivityCheckResult {
  ok?: boolean;
  overall_status?: ConnCheckStatus;
  summary?: string;
  summary_zh?: string;
  summary_en?: string;
  gateway_filter?: string;
  checked_at?: number;
  duration_ms?: number;
  local_service?: ConnCheckLocalService;
  proxy_and_deps?: ConnCheckProxyDeps;
  gateways?: ConnCheckGatewayItem[];
  mcp_protocol?: ConnCheckMcpProtocol;
  redacted_share_text?: string;
  error?: string;
}
