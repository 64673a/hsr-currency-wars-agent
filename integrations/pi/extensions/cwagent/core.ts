/**
 * cwagent Pi 扩展的纯逻辑层(不依赖 Pi 运行时,便于单测和复用)。
 *
 * 职责:
 * - 界面类型到 API 模式决策层(strategic / tactical / chooser / navigator)的映射,
 *   与 src/cwagent/orchestrator/screens.py 保持一致;
 * - 从 cwagent MCP 返回中解析轮次、新回合、对局编号、界面类型、结束/暂停状态;
 * - 兼容 Pi 原生内置 MCP(mcp__cwagent__<tool>)与 pi-mcp-adapter 工具命名;
 * - 解析无状态 Streamable HTTP /mcp 的 JSON 与 SSE 响应;
 * - 双模型顾问自动触发判定与配置读写。
 */

import * as fs from "node:fs";
import * as path from "node:path";

export type DecisionRole = "strategic" | "tactical" | "chooser" | "navigator";
export type ThinkingLevelName = "off" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max";

export const VALID_ROLES: readonly DecisionRole[] = ["strategic", "tactical", "chooser", "navigator"];
export const DEFAULT_THINKING_LEVELS: readonly ThinkingLevelName[] = [
	"off",
	"minimal",
	"low",
	"medium",
	"high",
];
export const VALID_THINKING_LEVELS: readonly ThinkingLevelName[] = [
	"off",
	"minimal",
	"low",
	"medium",
	"high",
	"xhigh",
	"max",
];
export const DEFAULT_ADVISOR_TIMEOUT_MS = 180_000;

/**
 * 与 Pi `getSupportedThinkingLevels` 对齐的回退计算:
 * - reasoning=false 返回 ["off"];
 * - off..high 默认支持,仅当 thinkingLevelMap 显式映射为 null 时隐藏;
 * - xhigh / max 仅当 thinkingLevelMap 显式映射到非 null 值时才支持。
 */
export function extractSupportedThinkingLevels(
	reasoning: boolean,
	levelMap?: Record<string, string | null | undefined>,
): ThinkingLevelName[] {
	if (!reasoning) return ["off"];
	return VALID_THINKING_LEVELS.filter((level) => {
		const mapped = levelMap?.[level];
		if (mapped === null) return false;
		if (level === "xhigh" || level === "max") return mapped !== undefined;
		return true;
	});
}

/**
 * 与 src/cwagent/orchestrator/screens.py 的 ROLES 保持一致:
 * - strategic: 战略与构筑定调(投资环境、投资策略、主角光环、机心巧匠改装、从师)
 * - tactical: 备战操作与特权赋予卡
 * - chooser: 常规事件与商店选择
 * - navigator: 难度选择、其他/找路界面
 */
export const SCREEN_ROLES: Readonly<Record<string, DecisionRole>> = {
	prepare: "tactical",
	privilege_choice: "tactical",
	environment_choice: "strategic",
	strategy_choice: "strategic",
	spotlight_choice: "strategic",
	spotlight_info: "strategic",
	spotlight_replace: "strategic",
	clara_mod: "strategic",
	mentor: "strategic",
	encounter_choice: "chooser",
	supply: "chooser",
	tea_break: "chooser",
	rail_shop: "chooser",
	black_market: "chooser",
	ranger: "chooser",
	dance: "chooser",
	garden: "chooser",
	hack: "chooser",
	equipment_reward: "chooser",
	dragon_bond: "chooser",
};

export const SCREEN_NAMES: Readonly<Record<string, string>> = {
	prepare: "备战",
	environment_choice: "投资环境",
	strategy_choice: "投资策略",
	spotlight_choice: "主角光环",
	encounter_choice: "遭遇节点",
	supply: "补给",
	tea_break: "幕后茶歇",
	difficulty: "难度选择",
	spotlight_info: "主角光环与奇遇详情",
	spotlight_replace: "替换主角光环",
	rail_shop: "开拓商店",
	black_market: "黑市商店",
	ranger: "巡海游侠任命",
	dance: "梦境交织共舞",
	garden: "奇兽花园",
	hack: "骇入效果",
	dragon_bond: "双龙吟",
	clara_mod: "机心巧匠改装",
	mentor: "从师",
	equipment_reward: "选择装备",
	privilege_choice: "特权赋予卡",
	mode_resume: "继续已有对局",
	abandon_confirm: "放弃已有对局确认",
	other: "其他界面",
};

export const ROLE_LABELS: Readonly<Record<DecisionRole, string>> = {
	strategic: "战略层",
	tactical: "战术备战层",
	chooser: "选择层",
	navigator: "导航层",
};

export const READONLY_TOOLS = new Set(["observe", "status", "rules", "snapshot", "lookup"]);
export const TURN_TOOLS = new Set(["start_run", "wait", "act", "continue_run"]);
export const CWAGENT_MCP_TOOLS = new Set([
	"rules",
	"start_run",
	"wait",
	"act",
	"lookup",
	"status",
	"snapshot",
	"observe",
	"stop_run",
	"pause_run",
	"continue_run",
	"hook",
]);

export interface CwagentPiConfig {
	mcpUrl: string;
	executorModel: string;
	executorThinking: ThinkingLevelName | "";
	advisorModel: string;
	advisorThinking: ThinkingLevelName;
	advisorRoles: DecisionRole[];
	advisorOnDemand: boolean;
	advisorTimeoutMs: number;
	autoContinue: boolean;
}

export const DEFAULT_CONFIG: CwagentPiConfig = {
	mcpUrl: "http://127.0.0.1:8770/mcp?agent=pi",
	executorModel: "",
	executorThinking: "",
	advisorModel: "",
	advisorThinking: "high",
	advisorRoles: ["strategic"],
	advisorOnDemand: true,
	advisorTimeoutMs: DEFAULT_ADVISOR_TIMEOUT_MS,
	autoContinue: true,
};

export interface TurnMeta {
	turn?: number;
	opening: boolean;
	runId?: string;
	screen?: string;
	role?: DecisionRole;
	ended: boolean;
	paused: boolean;
	waiting: boolean;
}

export interface AdvisorTriggerState {
	lastScreen?: string;
	lastAdvisedScreen?: string;
	lastAdvisedTurn?: number;
}

export function roleOfScreen(screen: string): DecisionRole {
	return SCREEN_ROLES[screen] ?? "navigator";
}

export function screenDisplayName(screen: string): string {
	return SCREEN_NAMES[screen] ?? screen;
}

const DIRECT_TOOL_RE = /^(?:mcp__)?(?:plugin_)?(?:cwagent_)?cwagent(?:__|_|[:/\-])([a-z0-9_]+)$/i;

/**
 * 识别一次工具调用是否属于 cwagent MCP 服务,返回小写工具名;否则返回 null。
 * 同时兼容:
 * - Pi 原生内置 MCP: mcp__cwagent__start_run
 * - pi-mcp-adapter 直接工具: cwagent_start_run
 * - pi-mcp-adapter 代理工具: toolName === "mcp" 且 input.server/tool 指向 cwagent
 */
export function extractCwagentTool(
	toolName: string,
	input?: Record<string, unknown>,
): string | null {
	const name = (toolName || "").trim();
	if (!name || name.toLowerCase() === "cwagent_ask_advisor") return null;

	const direct = DIRECT_TOOL_RE.exec(name);
	if (direct) {
		const matched = direct[1].toLowerCase();
		// 无 mcp__ 前缀时仅匹配 cwagent 真实 MCP 工具,避免误判本地自定义工具(如 cwagent_ask_advisor)
		if (name.toLowerCase().startsWith("mcp") || CWAGENT_MCP_TOOLS.has(matched)) {
			return matched;
		}
		return null;
	}

	if (name.toLowerCase() === "mcp" && input && typeof input === "object") {
		const server = String(input.server ?? input.serverName ?? "").trim().toLowerCase();
		const tool = String(input.tool ?? input.toolName ?? "").trim().toLowerCase();
		if (server === "cwagent" && tool) {
			return tool;
		}
		const toolMatch = DIRECT_TOOL_RE.exec(tool);
		if (toolMatch && CWAGENT_MCP_TOOLS.has(toolMatch[1].toLowerCase())) {
			return toolMatch[1].toLowerCase();
		}
	}

	return null;
}

/** 从 cwagent MCP 返回文本提取轮次、对局编号、界面类型与决策层。 */
export function parseTurnMeta(text: string): TurnMeta {
	const raw = text || "";
	const headMatch = /【([^】]+)】/.exec(raw);
	const head = headMatch ? headMatch[1] : "";

	const turnMatch = /第\s*(\d+)\s*轮/.exec(head);
	const runIdMatch = /对局\s+([^\s·】]+)/.exec(head);
	const opening = head.includes("新回合");

	// 回合开场和后续观察都带「程序判断的界面类型:<screen>」,取最后一次出现作为当前最新界面
	const screenMatches = [...raw.matchAll(/程序判断的界面类型[:：]\s*([a-z0-9_]+)/gi)];
	const screen = screenMatches.length > 0 ? screenMatches[screenMatches.length - 1][1].toLowerCase() : undefined;
	const role = screen ? roleOfScreen(screen) : undefined;

	const ended = head.includes("对局结束") || raw.includes("【对局结束】");
	const paused =
		head.includes("对局已暂停") ||
		head.includes("对局仍在暂停") ||
		raw.includes("【对局已暂停】") ||
		raw.includes("【对局仍在暂停】");
	const waiting = head.includes("还在等待") || raw.startsWith("还在等待");

	return {
		turn: turnMatch ? Number(turnMatch[1]) : undefined,
		opening,
		runId: runIdMatch ? runIdMatch[1] : undefined,
		screen,
		role,
		ended,
		paused,
		waiting,
	};
}

/**
 * 自动顾问触发判定:
 * - 已配置顾问模型;
 * - 当前回合未结束、未暂停、非纯等待;
 * - 当前界面所属的 API 决策层命中 advisorRoles(默认仅 strategic);
 * - 新回合首轮,或本回合内界面切换到新的命中界面时触发(同一界面重试不重复调用)。
 */
export function shouldAutoConsultAdvisor(
	meta: TurnMeta,
	config: CwagentPiConfig,
	state: AdvisorTriggerState,
): boolean {
	if (!config.advisorModel.trim()) return false;
	if (meta.ended || meta.paused || meta.waiting) return false;
	if (!meta.screen || !meta.role) return false;
	if (!config.advisorRoles.includes(meta.role)) return false;

	if (meta.turn !== undefined && state.lastAdvisedTurn === meta.turn) {
		return false;
	}
	if (meta.opening) {
		return true;
	}
	if (meta.screen !== state.lastScreen) {
		return true;
	}
	return false;
}

/** 构造扩展直调 /mcp(rules / snapshot / hook)的地址:去掉 wait,保留或补齐 agent=pi(避免在后端多出「未命名」agent)。 */
export function normalizeBaseMcpUrl(rawUrl: string, defaultAgent = "pi"): string | null {
	const trimmed = (rawUrl || "").trim();
	if (!trimmed) return null;
	try {
		const parsed = new URL(trimmed);
		if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
		const pathname = !parsed.pathname || parsed.pathname === "/" ? "/mcp" : parsed.pathname;
		parsed.searchParams.delete("wait");
		if (!parsed.searchParams.get("agent")?.trim()) {
			parsed.searchParams.set("agent", defaultAgent);
		}
		const query = parsed.searchParams.toString();
		return `${parsed.protocol}//${parsed.host}${pathname}${query ? `?${query}` : ""}`;
	} catch {
		return null;
	}
}

/** 解析 Streamable HTTP /mcp 的 JSON 或 SSE(text/event-stream) 响应。 */
export function parseMcpRpcResponse(raw: string): Record<string, unknown> | null {
	const text = (raw || "").trim();
	if (!text) return null;
	if (text.startsWith("{")) {
		try {
			const obj = JSON.parse(text);
			return obj && typeof obj === "object" && !Array.isArray(obj) ? (obj as Record<string, unknown>) : null;
		} catch {
			return null;
		}
	}
	let lastObj: Record<string, unknown> | null = null;
	for (const line of text.split(/\r?\n/)) {
		if (!line.startsWith("data:")) continue;
		const chunk = line.slice(5).trim();
		if (!chunk) continue;
		try {
			const obj = JSON.parse(chunk);
			if (obj && typeof obj === "object" && !Array.isArray(obj)) {
				lastObj = obj as Record<string, unknown>;
				if ("result" in lastObj) {
					return lastObj;
				}
			}
		} catch {
			// ignore malformed SSE chunk
		}
	}
	return lastObj;
}

/** 解析 "provider/modelId" 规格字符串。 */
export function parseModelSpec(spec: string): { provider: string; modelId: string } | null {
	const trimmed = (spec || "").trim();
	if (!trimmed) return null;
	const slash = trimmed.indexOf("/");
	if (slash <= 0 || slash === trimmed.length - 1) return null;
	return {
		provider: trimmed.slice(0, slash).trim(),
		modelId: trimmed.slice(slash + 1).trim(),
	};
}

export function formatModelSpec(provider: string, modelId: string): string {
	return `${provider}/${modelId}`;
}

export function normalizeConfig(raw: unknown): CwagentPiConfig {
	const obj = raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
	const execThinkingRaw = String(obj.executorThinking ?? "").trim().toLowerCase();
	const executorThinking = (VALID_THINKING_LEVELS as readonly string[]).includes(execThinkingRaw)
		? (execThinkingRaw as ThinkingLevelName)
		: "";

	const thinkingRaw = String(obj.advisorThinking ?? DEFAULT_CONFIG.advisorThinking).trim().toLowerCase();
	const advisorThinking = (VALID_THINKING_LEVELS as readonly string[]).includes(thinkingRaw)
		? (thinkingRaw as ThinkingLevelName)
		: DEFAULT_CONFIG.advisorThinking;

	let advisorRoles: DecisionRole[] = [...DEFAULT_CONFIG.advisorRoles];
	if (Array.isArray(obj.advisorRoles)) {
		advisorRoles = obj.advisorRoles
			.map((r) => String(r).trim().toLowerCase())
			.filter((r): r is DecisionRole => (VALID_ROLES as readonly string[]).includes(r));
	}

	const rawTimeout = Number(obj.advisorTimeoutMs);
	const advisorTimeoutMs =
		Number.isFinite(rawTimeout) && rawTimeout >= 1000 ? Math.round(rawTimeout) : DEFAULT_ADVISOR_TIMEOUT_MS;

	return {
		mcpUrl: String(obj.mcpUrl ?? DEFAULT_CONFIG.mcpUrl).trim() || DEFAULT_CONFIG.mcpUrl,
		executorModel: String(obj.executorModel ?? "").trim(),
		executorThinking,
		advisorModel: String(obj.advisorModel ?? "").trim(),
		advisorThinking,
		advisorRoles,
		advisorOnDemand: obj.advisorOnDemand === undefined ? true : Boolean(obj.advisorOnDemand),
		advisorTimeoutMs,
		autoContinue: obj.autoContinue === undefined ? true : Boolean(obj.autoContinue),
	};
}

export function loadConfigFile(configPath: string): CwagentPiConfig {
	try {
		const content = fs.readFileSync(configPath, "utf-8");
		return normalizeConfig(JSON.parse(content));
	} catch {
		return { ...DEFAULT_CONFIG, advisorRoles: [...DEFAULT_CONFIG.advisorRoles] };
	}
}

export function saveConfigFile(configPath: string, config: CwagentPiConfig): void {
	fs.mkdirSync(path.dirname(configPath), { recursive: true });
	fs.writeFileSync(configPath, JSON.stringify(config, null, 2) + "\n", "utf-8");
}

export function readMcpUrlFromAgentDir(agentDir: string): string | null {
	const mcpPath = path.join(agentDir, "mcp.json");
	try {
		const data = JSON.parse(fs.readFileSync(mcpPath, "utf-8")) as {
			mcpServers?: Record<string, { url?: string }>;
		};
		const rawUrl = data?.mcpServers?.cwagent?.url;
		return typeof rawUrl === "string" ? normalizeBaseMcpUrl(rawUrl) : null;
	} catch {
		return null;
	}
}

export function formatAdvisorSection(params: {
	advisorModel: string;
	screen?: string;
	role?: DecisionRole;
	advice: string;
}): string {
	const screenPart = params.screen
		? `${screenDisplayName(params.screen)}(${params.role ? ROLE_LABELS[params.role] : params.screen})`
		: "按需咨询";
	return [
		`## [战略顾问建议 · ${params.advisorModel} · ${screenPart}]`,
		params.advice.trim(),
		"（以上为顾问模型的战略参考，请结合当前最新截图标号与规则直接执行 `act`；若截图与建议细节冲突以当前截图为准。）",
	].join("\n");
}

/** 按 API 模式决策层生成给顾问模型的聚焦提问。 */
export function buildAutoAdvisorQuestion(screen: string, role: DecisionRole): string {
	const name = screenDisplayName(screen);
	if (role === "strategic") {
		return (
			`当前进入了战略层界面「${name}」(${screen})。` +
			"请结合本局档案与当前带标号截图，从最终成型上限、羁绊协同、现有角色/装备契合度与经济节奏出发，" +
			"给出最优选（及 1 个备选）和接下来本位面的阵容/留牌/合装方向。"
		);
	}
	if (role === "chooser") {
		return (
			`当前进入了选择层界面「${name}」(${screen})。` +
			"请结合当前血量、金币、阵容方向与截图上的选项详情，给出性价比最高的选择及简短理由。"
		);
	}
	if (role === "tactical") {
		return (
			`当前进入了战术备战层「${name}」(${screen})。` +
			"请结合当前血量、经济、商店/备战席与装备栏，给出本回合是否 D 牌/升人口、留卖哪些卡、站位与装备合成优先级。"
		);
	}
	return `当前界面为「${name}」(${screen})，请结合截图给出最稳妥的下一步建议。`;
}

/** 仅当用户输入显式调用 /skill:cwagent-play 时激活,避免在普通会话里提及 cwagent 就切走模型。 */
export function isExplicitCwagentPrompt(text: string): boolean {
	const raw = (text || "").trim();
	if (!raw) return false;
	return /^\/(?:skill:)?cwagent-play(?:\s|$)/i.test(raw);
}
