/**
 * cwagent Pi 扩展:
 * 1. 执行模型 + 顾问模型分工:执行模型常驻主会话(保持 Prompt Cache),关键节点按 API 模式决策层
 *    (默认 strategic:投资环境、投资策略、主角光环、机心巧匠改装、从师)自动咨询顾问模型,
 *    并注册 cwagent_ask_advisor 工具供执行模型在不确定时主动请教顾问。
 *    顾问首次调用时缓存一次 cwagent rules 作为稳定系统提示词前缀,兼顾规则理解与 Prompt Cache。
 * 2. /cwagent、/cwagent-models 与 /cwagent-play 命令:交互式选择执行模型、顾问模型、
 *    顾问思考强度与自动触发层,并在底栏显示当前配置;普通非下棋会话不篡改默认模型与底栏。
 * 3. 自动续行(agent_before_settle):复用 cwagent /mcp 的 hook 工具和会话归属判断,
 *    对局未结束时自动继续 wait,用户手动中止、暂停或换会话接手时放行。
 */

import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import * as piAi from "@earendil-works/pi-ai";
import type { AssistantMessage, ImageContent, Model, TextContent } from "@earendil-works/pi-ai";
import { type ExtensionAPI, type ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import {
	type AdvisorTriggerState,
	type CwagentPiConfig,
	type DecisionRole,
	type ThinkingLevelName,
	DEFAULT_ADVISOR_TIMEOUT_MS,
	DEFAULT_THINKING_LEVELS,
	READONLY_TOOLS,
	ROLE_LABELS,
	TURN_TOOLS,
	VALID_THINKING_LEVELS,
	buildAutoAdvisorQuestion,
	extractCwagentTool,
	extractSupportedThinkingLevels,
	formatAdvisorSection,
	formatModelSpec,
	isExplicitCwagentPrompt,
	loadConfigFile,
	normalizeBaseMcpUrl,
	parseMcpRpcResponse,
	parseModelSpec,
	parseTurnMeta,
	readMcpUrlFromAgentDir,
	saveConfigFile,
	screenDisplayName,
	shouldAutoConsultAdvisor,
} from "./core.ts";

const MAX_CONSECUTIVE_CONTINUES = 8;
const HOOK_TIMEOUT_MS = 3000;
const SNAPSHOT_TIMEOUT_MS = 8000;
const RULES_TIMEOUT_MS = 10000;

const ADVISOR_SYSTEM_PROMPT = `你是《崩坏:星穹铁道》「货币战争 S2 入画奇航」的战略顾问模型。
主会话的执行模型正在实时操作游戏,你不需要输出工具调用或逐点击坐标,只需结合「玩法规则」「本局档案 / 局面信息」和「当前带标号截图」给出清晰、可直接落地的决策建议。

请用简洁中文按以下结构回答(控制在 250~450 字内):
1. **推荐选择 / 结论**:直接给出最优选(若截图有选项名称或编号,明确写出名称和标号),以及 1 个次选备胎。
2. **核心理由**:结合当前羁绊、核心角色、血量、金币、已有装备与投资环境/策略说明为什么这么选。
3. **本阶段执行要点**:告诉执行模型接下来备战/选卡时应主留哪些角色、优先合成什么装备、是否需要 D 牌或攒钱/升人口。

不要虚构截图中不存在的选项或数值;若截图和文字信息有冲突,以截图为准。`;

interface McpCallResult {
	text: string;
	images: ImageContent[];
	isError: boolean;
}

function getAgentDir(): string {
	return process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(), ".pi", "agent");
}

function getConfigPath(): string {
	if (process.env.CWAGENT_PI_CONFIG) {
		return process.env.CWAGENT_PI_CONFIG;
	}
	return path.join(getAgentDir(), "extensions", "cwagent", "config.json");
}

function resolveMcpUrl(config: CwagentPiConfig): string | null {
	const envUrl = normalizeBaseMcpUrl(process.env.CWAGENT_MCP_URL ?? "");
	if (envUrl) return envUrl;
	const fromMcpJson = readMcpUrlFromAgentDir(getAgentDir());
	if (fromMcpJson) return fromMcpJson;
	return normalizeBaseMcpUrl(config.mcpUrl);
}

async function callMcpToolDirect(
	mcpUrl: string,
	name: string,
	args: Record<string, unknown>,
	timeoutMs: number,
	signal?: AbortSignal,
): Promise<McpCallResult | null> {
	const controller = new AbortController();
	const timer = setTimeout(() => controller.abort(), timeoutMs);
	const onAbort = () => controller.abort();
	if (signal) {
		if (signal.aborted) {
			clearTimeout(timer);
			return null;
		}
		signal.addEventListener("abort", onAbort, { once: true });
	}
	try {
		const resp = await fetch(mcpUrl, {
			method: "POST",
			headers: {
				"Content-Type": "application/json",
				Accept: "application/json, text/event-stream",
			},
			body: JSON.stringify({
				jsonrpc: "2.0",
				id: Date.now(),
				method: "tools/call",
				params: { name, arguments: args },
			}),
			signal: controller.signal,
		});
		if (!resp.ok) return null;
		const raw = await resp.text();
		const rpc = parseMcpRpcResponse(raw);
		if (!rpc || !rpc.result || typeof rpc.result !== "object") return null;
		const result = rpc.result as {
			isError?: boolean;
			content?: Array<{ type?: string; text?: string; data?: string; mimeType?: string }>;
		};
		const texts: string[] = [];
		const images: ImageContent[] = [];
		for (const item of result.content ?? []) {
			if (item.type === "text" && typeof item.text === "string") {
				texts.push(item.text);
			} else if (item.type === "image" && typeof item.data === "string") {
				images.push({
					type: "image",
					data: item.data,
					mimeType: item.mimeType || "image/jpeg",
				});
			}
		}
		return {
			text: texts.join("\n"),
			images,
			isError: Boolean(result.isError),
		};
	} catch {
		return null;
	} finally {
		clearTimeout(timer);
		if (signal) signal.removeEventListener("abort", onAbort);
	}
}

async function callHookTool(
	mcpUrl: string,
	event: "tool" | "stop",
	session: string,
): Promise<Record<string, unknown> | null> {
	const res = await callMcpToolDirect(mcpUrl, "hook", { event, session }, HOOK_TIMEOUT_MS);
	if (!res || res.isError || !res.text.trim()) return null;
	try {
		const parsed = JSON.parse(res.text);
		return parsed && typeof parsed === "object" && !Array.isArray(parsed)
			? (parsed as Record<string, unknown>)
			: null;
	} catch {
		return null;
	}
}

function supportedThinkingLevelsForModel(model: Model<any> | undefined): ThinkingLevelName[] {
	if (!model) return [...DEFAULT_THINKING_LEVELS];
	const fn = (piAi as { getSupportedThinkingLevels?: (m: Model<any>) => ThinkingLevelName[] })
		.getSupportedThinkingLevels;
	if (typeof fn === "function") {
		const levels = fn(model);
		if (Array.isArray(levels) && levels.length > 0) {
			return levels;
		}
	}
	const levelMap = (model as unknown as { thinkingLevelMap?: Record<string, string | null | undefined> })
		?.thinkingLevelMap;
	return extractSupportedThinkingLevels(Boolean(model.reasoning), levelMap);
}

function findModel(ctx: ExtensionContext, spec: string): Model<any> | undefined {
	const parsed = parseModelSpec(spec);
	if (!parsed) return undefined;
	return ctx.modelRegistry.find(parsed.provider, parsed.modelId);
}

function listSelectableModels(ctx: ExtensionContext): Model<any>[] {
	const available =
		ctx.scopedModels.length > 0
			? ctx.scopedModels.map((entry) => entry.model)
			: ctx.modelRegistry.getAvailable();
	const list = available.length > 0 ? available : ctx.modelRegistry.getAll();
	// 优先展示支持图片输入的模型(货币战争需要看图)
	return [...list].sort((a, b) => {
		const aImg = a.input.includes("image") ? 0 : 1;
		const bImg = b.input.includes("image") ? 0 : 1;
		if (aImg !== bImg) return aImg - bImg;
		return formatModelSpec(a.provider, a.id).localeCompare(formatModelSpec(b.provider, b.id));
	});
}

function modelLabel(m: Model<any>, currentSpec: string): string {
	const spec = formatModelSpec(m.provider, m.id);
	const tags: string[] = [];
	if (m.input.includes("image")) tags.push("图");
	if (m.reasoning) tags.push("思考");
	const mark = spec === currentSpec ? " ★" : "";
	return `${spec}  (${m.name}${tags.length ? ` · ${tags.join("/")}` : ""})${mark}`;
}

async function pickModel(
	ctx: ExtensionContext,
	title: string,
	currentSpec: string,
	allowDisable: boolean,
): Promise<string | null | undefined> {
	const models = listSelectableModels(ctx);
	if (models.length === 0) {
		ctx.ui.notify("未找到可用模型，请先在 Pi 中配置模型厂商与凭据。", "warning");
		return undefined;
	}
	const items: Array<{ label: string; value: string }> = [];
	if (allowDisable) {
		items.push({
			label: `关闭顾问模型（全程只用执行模型）${currentSpec ? "" : " ★"}`,
			value: "",
		});
	}
	for (const m of models) {
		items.push({
			label: modelLabel(m, currentSpec),
			value: formatModelSpec(m.provider, m.id),
		});
	}
	const chosen = await ctx.ui.select(
		title,
		items.map((i) => i.label),
	);
	if (!chosen) return undefined;
	const hit = items.find((i) => i.label === chosen);
	return hit ? hit.value : undefined;
}

function extractTextFromContent(content: ReadonlyArray<TextContent | ImageContent>): string {
	return content
		.filter((c): c is TextContent => c.type === "text")
		.map((c) => c.text)
		.join("\n");
}

function extractImagesFromContent(content: ReadonlyArray<TextContent | ImageContent>): ImageContent[] {
	return content.filter((c): c is ImageContent => c.type === "image");
}

function extractAssistantText(msg: { content: ReadonlyArray<{ type: string; text?: string }> }): string {
	return msg.content
		.filter((part): part is { type: "text"; text: string } => part.type === "text" && typeof part.text === "string")
		.map((part) => part.text)
		.join("\n")
		.trim();
}

export default function cwagentExtension(pi: ExtensionAPI): void {
	const configPath = getConfigPath();
	let config: CwagentPiConfig = loadConfigFile(configPath);
	let configMtimeMs = 0;

	function syncConfigFromDisk(): boolean {
		try {
			const stat = fs.statSync(configPath);
			if (stat.mtimeMs !== configMtimeMs) {
				configMtimeMs = stat.mtimeMs;
				config = loadConfigFile(configPath);
				applyFlagOverrides();
				return true;
			}
		} catch {
			// config.json 不存在时沿用内存配置
		}
		return false;
	}

	// 会话内运行状态
	let cwagentMode = false; // 仅在用户显式启用或使用 cwagent 时激活,避免干扰普通编程会话
	let sessionActive = false;
	let consecutiveContinues = 0;
	let latestTurnText = "";
	let latestImages: ImageContent[] = [];
	let latestScreen: string | undefined;
	let latestRunId: string | undefined;
	let cachedRules = "";
	let advisorState: AdvisorTriggerState = {};
	let lastWarnedExecutorSpec = "";

	// 注册命令行覆盖参数,方便直接 pi --cwagent-executor ... --cwagent-advisor ... 启动
	pi.registerFlag("cwagent-executor", {
		description: "cwagent 执行模型 (provider/modelId)",
		type: "string",
	});
	pi.registerFlag("cwagent-executor-thinking", {
		description: "cwagent 执行思考强度 (off|minimal|low|medium|high|xhigh|max)",
		type: "string",
	});
	pi.registerFlag("cwagent-advisor", {
		description: "cwagent 顾问模型 (provider/modelId)",
		type: "string",
	});
	pi.registerFlag("cwagent-advisor-thinking", {
		description: "cwagent 顾问思考强度 (off|minimal|low|medium|high|xhigh|max)",
		type: "string",
	});

	function syncAdvisorTool(): void {
		// 仅在已进入 cwagent 对局/配置模式、配置了顾问模型且勾选了「不确定时询问意见」时暴露工具,保证普通会话隔离
		const shouldExposeAdvisor =
			cwagentMode && Boolean(config.advisorModel) && config.advisorOnDemand;
		const active = pi.getActiveTools();
		const hasAdvisor = active.includes("cwagent_ask_advisor");
		if (shouldExposeAdvisor && !hasAdvisor) {
			pi.setActiveTools([...active, "cwagent_ask_advisor"]);
		} else if (!shouldExposeAdvisor && hasAdvisor) {
			pi.setActiveTools(active.filter((name) => name !== "cwagent_ask_advisor"));
		}
	}

	function updateFooter(ctx: ExtensionContext): void {
		if (!ctx.hasUI || !cwagentMode) return;
		const execName =
			config.executorModel ||
			(ctx.model ? formatModelSpec(ctx.model.provider, ctx.model.id) : "默认");
		const advisorEnabled = Boolean(
			config.advisorModel && (config.advisorRoles.length > 0 || config.advisorOnDemand),
		);
		const tags = [
			...config.advisorRoles,
			...(config.advisorOnDemand ? ["按需"] : []),
		];
		const advName = advisorEnabled ? `${config.advisorModel} (${tags.join(",")})` : "关";
		ctx.ui.setStatus("cwagent", `cwagent 执行:${execName} | 顾问:${advName}`);
	}

	function applyFlagOverrides(): boolean {
		let explicit = false;
		const flagExec = pi.getFlag("cwagent-executor");
		if (typeof flagExec === "string" && flagExec.trim()) {
			config.executorModel = flagExec.trim();
			explicit = true;
		}
		const flagExecThink = pi.getFlag("cwagent-executor-thinking");
		if (
			typeof flagExecThink === "string" &&
			(VALID_THINKING_LEVELS as readonly string[]).includes(flagExecThink.trim().toLowerCase())
		) {
			config.executorThinking = flagExecThink.trim().toLowerCase() as ThinkingLevelName;
			explicit = true;
		}
		const flagAdv = pi.getFlag("cwagent-advisor");
		if (typeof flagAdv === "string" && flagAdv.trim()) {
			config.advisorModel = flagAdv.trim();
			explicit = true;
		}
		const flagThink = pi.getFlag("cwagent-advisor-thinking");
		if (
			typeof flagThink === "string" &&
			(VALID_THINKING_LEVELS as readonly string[]).includes(flagThink.trim().toLowerCase())
		) {
			config.advisorThinking = flagThink.trim().toLowerCase() as ThinkingLevelName;
			explicit = true;
		}
		return explicit;
	}

	async function ensureExecutorModel(ctx: ExtensionContext): Promise<void> {
		if (config.executorModel) {
			const target = findModel(ctx, config.executorModel);
			if (!target) {
				if (ctx.hasUI && lastWarnedExecutorSpec !== config.executorModel) {
					lastWarnedExecutorSpec = config.executorModel;
					ctx.ui.notify(
						`找不到配置的执行模型 ${config.executorModel}，将继续使用当前模型（可运行 /cwagent 重新选择）。`,
						"warning",
					);
				}
			} else if (!ctx.model || ctx.model.provider !== target.provider || ctx.model.id !== target.id) {
				const ok = await pi.setModel(target);
				if (ok) {
					lastWarnedExecutorSpec = "";
				} else if (ctx.hasUI && lastWarnedExecutorSpec !== config.executorModel) {
					lastWarnedExecutorSpec = config.executorModel;
					ctx.ui.notify(
						`切换到执行模型 ${config.executorModel} 失败（可能缺少对应凭据），将继续使用当前模型。`,
						"warning",
					);
				}
			} else {
				lastWarnedExecutorSpec = "";
			}
		} else {
			lastWarnedExecutorSpec = "";
		}
		if (config.executorThinking) {
			pi.setThinkingLevel(config.executorThinking);
		}
	}

	async function ensureAdvisorRules(mcpUrl: string | null, signal?: AbortSignal): Promise<string> {
		if (cachedRules || !mcpUrl) return cachedRules;
		const res = await callMcpToolDirect(mcpUrl, "rules", {}, RULES_TIMEOUT_MS, signal);
		if (res && !res.isError && res.text.trim()) {
			cachedRules = res.text.trim();
		}
		return cachedRules;
	}

	async function consultAdvisor(
		ctx: ExtensionContext,
		params: {
			question: string;
			screen?: string;
			role?: DecisionRole;
			turnText?: string;
			images?: ImageContent[];
			fetchSnapshot: boolean;
			includeRules?: boolean;
		},
	): Promise<{ ok: true; advice: string; modelSpec: string } | { ok: false; error: string }> {
		if (!config.advisorModel) {
			return { ok: false, error: "未配置顾问模型，请先运行 /cwagent 选择顾问模型。" };
		}
		const advisorModel = findModel(ctx, config.advisorModel);
		if (!advisorModel) {
			return {
				ok: false,
				error: `找不到顾问模型 ${config.advisorModel}，请运行 /cwagent 重新选择可用模型。`,
			};
		}

		const timeoutMs = config.advisorTimeoutMs || DEFAULT_ADVISOR_TIMEOUT_MS;
		const timeoutSec = Math.max(1, Math.round(timeoutMs / 1000));
		const timeoutController = new AbortController();
		let timedOut = false;
		const onParentAbort = () => timeoutController.abort();
		if (ctx.signal) {
			if (ctx.signal.aborted) {
				return { ok: false, error: "已取消顾问咨询" };
			}
			ctx.signal.addEventListener("abort", onParentAbort, { once: true });
		}
		const timer = setTimeout(() => {
			timedOut = true;
			timeoutController.abort();
		}, timeoutMs);

		try {
			let snapshotText = "";
			let images: ImageContent[] = params.images ? [...params.images] : [];
			const mcpUrl = resolveMcpUrl(config);

			if (params.includeRules !== false && mcpUrl) {
				await ensureAdvisorRules(mcpUrl, timeoutController.signal);
			}
			if (params.fetchSnapshot && mcpUrl) {
				const snap = await callMcpToolDirect(
					mcpUrl,
					"snapshot",
					{},
					SNAPSHOT_TIMEOUT_MS,
					timeoutController.signal,
				);
				if (snap && !snap.isError) {
					snapshotText = snap.text;
					if (images.length === 0 && snap.images.length > 0) {
						images = snap.images;
					}
				}
			}
			if (timeoutController.signal.aborted) {
				return {
					ok: false,
					error: timedOut ? `顾问模型响应超时(${timeoutSec}s)` : "已取消顾问咨询",
				};
			}
			if (images.length === 0 && latestImages.length > 0) {
				images = [...latestImages];
			}

			const sections: string[] = [];
			if (params.screen) {
				const roleText = params.role ? `${ROLE_LABELS[params.role]} (${params.role})` : "";
				sections.push(`## 咨询背景\n当前界面: ${screenDisplayName(params.screen)} (${params.screen}) ${roleText}`);
			}
			sections.push(`## 需要你判断的问题\n${params.question}`);
			if (snapshotText) {
				sections.push(`## 本局完整档案(snapshot)\n${snapshotText}`);
			}
			// 若 snapshot 里未覆盖当前这一轮新增文本(或没拿到 snapshot),附带当前回合文本
			const turnText = params.turnText || latestTurnText;
			if (turnText && !snapshotText) {
				sections.push(`## 当前局面信息\n${turnText}`);
			}

			const userContent: (TextContent | ImageContent)[] = [
				{ type: "text", text: sections.join("\n\n") },
			];
			if (advisorModel.input.includes("image")) {
				for (const img of images) {
					userContent.push(img);
				}
			}

			const systemPrompt =
				params.includeRules !== false && cachedRules
					? `${ADVISOR_SYSTEM_PROMPT}\n\n---\n\n以下是游戏规则与通用经验参考:\n\n${cachedRules}`
					: ADVISOR_SYSTEM_PROMPT;

			const reasoning =
				advisorModel.reasoning && config.advisorThinking !== "off"
					? config.advisorThinking
					: undefined;
			const stream = ctx.modelRegistry.streamSimple(
				advisorModel,
				{
					systemPrompt,
					messages: [
						{
							role: "user",
							content: userContent,
							timestamp: Date.now(),
						},
					],
				},
				{
					reasoning,
					signal: timeoutController.signal,
					disableContinuation: true,
					cacheRetention: "short",
				},
			);
			const resultPromise = stream.result();
			// 防止超时后底层流晚到 reject 引发未捕获异常
			resultPromise.catch(() => {});
			const assistantMsg = await new Promise<AssistantMessage>((resolve, reject) => {
				if (timeoutController.signal.aborted) {
					reject(new Error(timedOut ? `顾问模型响应超时(${timeoutSec}s)` : "已取消顾问咨询"));
					return;
				}
				const onAbort = () => {
					reject(new Error(timedOut ? `顾问模型响应超时(${timeoutSec}s)` : "已取消顾问咨询"));
				};
				timeoutController.signal.addEventListener("abort", onAbort, { once: true });
				resultPromise.then(
					(msg) => {
						timeoutController.signal.removeEventListener("abort", onAbort);
						resolve(msg);
					},
					(err) => {
						timeoutController.signal.removeEventListener("abort", onAbort);
						reject(err);
					},
				);
			});
			if (assistantMsg.stopReason === "error" || assistantMsg.stopReason === "aborted") {
				return {
					ok: false,
					error: timedOut
						? `顾问模型响应超时(${timeoutSec}s)`
						: assistantMsg.errorMessage || `顾问调用终止(${assistantMsg.stopReason})`,
				};
			}
			const advice = extractAssistantText(assistantMsg);
			if (!advice) {
				return { ok: false, error: "顾问模型未返回文本建议。" };
			}
			return {
				ok: true,
				advice,
				modelSpec: formatModelSpec(advisorModel.provider, advisorModel.id),
			};
		} catch (err) {
			if (timedOut) {
				return { ok: false, error: `顾问模型响应超时(${timeoutSec}s)` };
			}
			const message = err instanceof Error ? err.message : String(err);
			return { ok: false, error: message };
		} finally {
			clearTimeout(timer);
			if (ctx.signal) ctx.signal.removeEventListener("abort", onParentAbort);
		}
	}

	async function openConfigMenu(ctx: ExtensionContext): Promise<void> {
		if (!ctx.hasUI) {
			return;
		}
		cwagentMode = true;
		while (true) {
			const execDisplay =
				config.executorModel ||
				(ctx.model ? `${formatModelSpec(ctx.model.provider, ctx.model.id)} (跟随当前)` : "未指定");
			const execThinkDisplay = config.executorThinking || "跟随 Pi 默认";
			const advDisplay = config.advisorModel || "未启用";
			const scopeTags = [
				...config.advisorRoles,
				...(config.advisorOnDemand ? ["不确定时询问"] : []),
			];
			const rolesDisplay = scopeTags.length > 0 ? scopeTags.join(", ") : "已全关（不用顾问）";

			const choices = [
				`1. 执行模型 (Executor): ${execDisplay}`,
				`2. 执行思考强度: ${execThinkDisplay}`,
				`3. 顾问模型 (Advisor): ${advDisplay}`,
				`4. 顾问思考强度: ${config.advisorThinking}`,
				`5. 顾问介入时机: ${rolesDisplay}`,
				`6. 对局自动续行: ${config.autoContinue ? "开启" : "关闭"}`,
				"完成并返回",
			];
			const selected = await ctx.ui.select("货币战争 Agent · 执行 / 顾问双模型配置", choices);
			if (!selected || selected.startsWith("完成")) {
				break;
			}

			if (selected.startsWith("1.")) {
				const picked = await pickModel(
					ctx,
					"选择执行模型（主会话常驻，负责常规备战与操作，推荐快且支持看图的模型）",
					config.executorModel || (ctx.model ? formatModelSpec(ctx.model.provider, ctx.model.id) : ""),
					false,
				);
				if (picked) {
					config.executorModel = picked;
					saveConfigFile(configPath, config);
					await ensureExecutorModel(ctx);
					updateFooter(ctx);
					ctx.ui.notify(`已将执行模型设为 ${picked}`, "info");
				}
			} else if (selected.startsWith("2.")) {
				const execModel = config.executorModel ? findModel(ctx, config.executorModel) : ctx.model;
				const supported = supportedThinkingLevelsForModel(execModel);
				const picked = await ctx.ui.select("选择执行模型思考强度", ["默认（跟随 Pi）", ...supported]);
				if (picked) {
					config.executorThinking = picked.startsWith("默认") ? "" : (picked as ThinkingLevelName);
					saveConfigFile(configPath, config);
					await ensureExecutorModel(ctx);
					ctx.ui.notify(`执行思考强度已设为 ${config.executorThinking || "默认"}`, "info");
				}
			} else if (selected.startsWith("3.")) {
				const picked = await pickModel(
					ctx,
					"选择顾问模型（关键节点自动咨询 + 不确定时主动请教，推荐强推理且支持看图的模型）",
					config.advisorModel,
					true,
				);
				if (picked !== undefined) {
					config.advisorModel = picked;
					saveConfigFile(configPath, config);
					syncAdvisorTool();
					updateFooter(ctx);
					ctx.ui.notify(
						picked ? `已将顾问模型设为 ${picked}` : "已关闭顾问模型（全程仅使用执行模型）",
						"info",
					);
				}
			} else if (selected.startsWith("4.")) {
				const advModel = config.advisorModel ? findModel(ctx, config.advisorModel) : undefined;
				const supported = supportedThinkingLevelsForModel(advModel);
				const picked = await ctx.ui.select("选择顾问模型思考强度", supported);
				if (picked) {
					config.advisorThinking = picked as ThinkingLevelName;
					saveConfigFile(configPath, config);
					ctx.ui.notify(`顾问思考强度已设为 ${picked}`, "info");
				}
			} else if (selected.startsWith("5.")) {
				const roleDefs: Array<{ role: DecisionRole; label: string }> = [
					{ role: "strategic", label: "战略层（环境 / 策略 / 光环 / 改装 / 从师）" },
					{ role: "chooser", label: "选择层（遭遇 / 补给 / 商店 / 花园等）" },
					{ role: "tactical", label: "备战层（每回合备战）" },
				];
				while (true) {
					const items = [
						...roleDefs.map(
							(d) => `[${config.advisorRoles.includes(d.role) ? "x" : " "}] ${d.label}`,
						),
						`[${config.advisorOnDemand ? "x" : " "}] 其他不确定时询问意见`,
					];
					const picked = await ctx.ui.select("勾选顾问介入时机（全不勾=不用顾问模型）", [
						...items,
						"完成",
					]);
					if (!picked || picked === "完成") break;
					const idx = items.indexOf(picked);
					if (idx < 0) break;
					if (idx < roleDefs.length) {
						const role = roleDefs[idx].role;
						config.advisorRoles = config.advisorRoles.includes(role)
							? config.advisorRoles.filter((r) => r !== role)
							: [...config.advisorRoles, role];
					} else {
						config.advisorOnDemand = !config.advisorOnDemand;
					}
					saveConfigFile(configPath, config);
					syncAdvisorTool();
					updateFooter(ctx);
				}
				const summary = [
					...config.advisorRoles,
					...(config.advisorOnDemand ? ["不确定时询问"] : []),
				];
				ctx.ui.notify(
					`顾问介入时机: ${summary.join(", ") || "已全关（不用顾问）"}`,
					"info",
				);
			} else if (selected.startsWith("6.")) {
				config.autoContinue = !config.autoContinue;
				saveConfigFile(configPath, config);
				ctx.ui.notify(`自动续行已${config.autoContinue ? "开启" : "关闭"}`, "info");
			}
		}
		syncAdvisorTool();
		updateFooter(ctx);
	}

	pi.on("session_start", async (_event, ctx) => {
		config = loadConfigFile(configPath);
		const explicitFlags = applyFlagOverrides();
		cwagentMode = explicitFlags;
		sessionActive = false;
		consecutiveContinues = 0;
		latestTurnText = "";
		latestImages = [];
		latestScreen = undefined;
		latestRunId = undefined;
		cachedRules = "";
		advisorState = {};
		lastWarnedExecutorSpec = "";

		if (explicitFlags) {
			await ensureExecutorModel(ctx);
			updateFooter(ctx);
		}
		syncAdvisorTool();
	});

	pi.on("before_agent_start", async (event, ctx) => {
		const changed = syncConfigFromDisk();
		const promptText = event.messageType === "user" ? event.prompt : "";
		if (isExplicitCwagentPrompt(promptText) && !cwagentMode) {
			cwagentMode = true;
			await ensureExecutorModel(ctx);
			updateFooter(ctx);
		} else if (changed && cwagentMode) {
			await ensureExecutorModel(ctx);
			updateFooter(ctx);
		}
		syncAdvisorTool();
	});

	pi.on("model_select", (_event, ctx) => {
		updateFooter(ctx);
	});

	pi.registerCommand("cwagent", {
		description: "配置货币战争 Agent 的执行模型、顾问模型与自动触发层",
		handler: async (_args, ctx) => {
			await openConfigMenu(ctx);
		},
	});

	pi.registerCommand("cwagent-models", {
		description: "选择货币战争 Agent 的执行模型和顾问模型",
		handler: async (_args, ctx) => {
			await openConfigMenu(ctx);
		},
	});

	pi.registerCommand("cwagent-play", {
		description: "选择/确认双模型并开始一局《崩坏:星穹铁道》货币战争（可选难度，如 A8-1）",
		handler: async (args, ctx) => {
			cwagentMode = true;
			if (ctx.hasUI && (!config.executorModel || !config.advisorModel)) {
				const action = await ctx.ui.select("开局前确认执行 / 顾问模型分工", [
					"先选择执行模型和顾问模型",
					`直接开局（执行:${config.executorModel || (ctx.model ? formatModelSpec(ctx.model.provider, ctx.model.id) : "当前模型")} / 顾问:${config.advisorModel || "未启用"}）`,
				]);
				if (!action) return;
				if (action.startsWith("先选择")) {
					await openConfigMenu(ctx);
				}
			}
			await ensureExecutorModel(ctx);
			syncAdvisorTool();
			updateFooter(ctx);
			const difficulty = args.trim();
			const prompt = difficulty ? `/skill:cwagent-play ${difficulty}` : "/skill:cwagent-play";
			pi.sendUserMessage(prompt, { expandPromptTemplates: true });
		},
	});

	pi.registerTool({
		name: "cwagent_ask_advisor",
		label: "Ask CWAgent Advisor",
		defaultActive: false,
		description:
			"向更强的顾问模型请教《崩坏:星穹铁道》货币战争的策略与决策。当你处于备战大转阵、装备合成取舍、D牌/升人口时机、复杂三选一或对下一步不确定时调用；顾问会自动收到玩法规则、本局档案(snapshot)和当前截图并返回简洁建议。",
		promptSnippet: "Uncertain in Currency Wars? Call cwagent_ask_advisor to get strategic advice from the advisor model.",
		promptGuidelines: [
			"Call cwagent_ask_advisor during Currency Wars when uncertain about team pivot, equipment synthesis, roll/level timing, or tough choices.",
		],
		parameters: Type.Object({
			question: Type.String({
				description: "你想向顾问确认的具体问题或备选方案对比（简明扼要）",
			}),
			include_snapshot: Type.Optional(
				Type.Boolean({
					description: "是否自动附带 cwagent 的最新 snapshot 档案和截图（默认 true）",
				}),
			),
		}),
		async execute(_toolCallId, params, _signal, onUpdate, ctx) {
			syncConfigFromDisk();
			cwagentMode = true;
			updateFooter(ctx);
			if (!config.advisorModel || !config.advisorOnDemand) {
				return {
					content: [
						{
							type: "text",
							text: "当前未启用顾问模型按需咨询，请由你直接根据当前截图和规则做决定。",
						},
					],
					details: { skipped: true },
				};
			}
			onUpdate?.({
				content: [{ type: "text", text: `正在咨询顾问模型 ${config.advisorModel}...` }],
				details: { advisorModel: config.advisorModel },
			});
			const includeSnapshot = params.include_snapshot !== false;
			const result = await consultAdvisor(ctx, {
				question: params.question,
				screen: latestScreen,
				role: latestScreen ? parseTurnMeta(`程序判断的界面类型:${latestScreen}`).role : undefined,
				turnText: latestTurnText,
				images: latestImages,
				fetchSnapshot: includeSnapshot,
				includeRules: includeSnapshot,
			});
			if (!result.ok) {
				return {
					content: [
						{
							type: "text",
							text: `顾问模型调用失败(${result.error})，请直接结合当前截图和规则做决定。`,
						},
					],
					details: { error: result.error },
				};
			}
			const formatted = formatAdvisorSection({
				advisorModel: result.modelSpec,
				screen: latestScreen,
				advice: result.advice,
			});
			return {
				content: [{ type: "text", text: formatted }],
				details: { advisorModel: result.modelSpec, screen: latestScreen },
			};
		},
	});

	pi.on("tool_result", async (event, ctx) => {
		const tool = extractCwagentTool(event.toolName, event.input);
		if (!tool) return undefined;
		const configChanged = syncConfigFromDisk();
		const enteringPlayMode = TURN_TOOLS.has(tool) && !cwagentMode;
		if (enteringPlayMode) {
			cwagentMode = true;
		}
		if (cwagentMode && (enteringPlayMode || configChanged)) {
			// 刚进入对局或在网页端改过配置时,当回合立即切换执行模型/思考强度并刷新顾问工具状态
			await ensureExecutorModel(ctx);
			syncAdvisorTool();
			updateFooter(ctx);
		}

		const text = extractTextFromContent(event.content);
		const images = extractImagesFromContent(event.content);
		const mcpUrl = resolveMcpUrl(config);
		const sessionId = ctx.sessionManager.getSessionId();

		// 1. 维护自动续行的会话归属标记
		if (tool === "stop_run" && !event.isError) {
			const mode = String(event.input?.mode ?? "").trim().toLowerCase();
			if (mode === "" || mode === "now") {
				sessionActive = false;
				consecutiveContinues = 0;
			}
		} else if (!READONLY_TOOLS.has(tool) && !event.isError) {
			sessionActive = true;
			consecutiveContinues = 0;
			if (mcpUrl && sessionId) {
				await callHookTool(mcpUrl, "tool", sessionId);
			}
		}

		if (!TURN_TOOLS.has(tool) || event.isError) {
			return undefined;
		}

		// 2. 更新当前局面缓存
		const meta = parseTurnMeta(text);
		if (meta.runId && meta.runId !== latestRunId) {
			latestRunId = meta.runId;
			cachedRules = ""; // 新开局清空规则缓存(攻略/记忆设置可能变了)
			advisorState = {};
		}
		if (text) latestTurnText = text;
		if (images.length > 0) latestImages = images;
		if (meta.screen) latestScreen = meta.screen;

		if (meta.ended) {
			sessionActive = false;
			consecutiveContinues = 0;
			advisorState = {};
			cachedRules = "";
			return undefined;
		}
		if (meta.paused) {
			return undefined;
		}

		// 3. 命中顾问决策层时自动调用顾问模型,把建议附加到当前 tool_result 尾部
		const trigger = shouldAutoConsultAdvisor(meta, config, advisorState);
		if (meta.screen) {
			advisorState.lastScreen = meta.screen;
		}
		if (!trigger) {
			return undefined;
		}

		advisorState.lastAdvisedScreen = meta.screen;
		if (meta.turn !== undefined) {
			advisorState.lastAdvisedTurn = meta.turn;
		}

		if (ctx.hasUI) {
			ctx.ui.notify(
				`[${screenDisplayName(meta.screen!)}/${ROLE_LABELS[meta.role!]}] 自动咨询顾问 ${config.advisorModel}...`,
				"info",
			);
		}

		const question = buildAutoAdvisorQuestion(meta.screen!, meta.role!);
		const adviceResult = await consultAdvisor(ctx, {
			question,
			screen: meta.screen,
			role: meta.role,
			turnText: text,
			images,
			fetchSnapshot: true,
			includeRules: true,
		});

		const addonText = adviceResult.ok
			? formatAdvisorSection({
					advisorModel: adviceResult.modelSpec,
					screen: meta.screen,
					role: meta.role,
					advice: adviceResult.advice,
				})
			: `\n## [战略顾问提示]\n自动咨询顾问模型失败(${adviceResult.error})，请直接由你结合当前局面与截图判断。`;

		return {
			content: [...event.content, { type: "text", text: `\n\n${addonText}` }],
			structuredContent: event.structuredContent,
		};
	});

	pi.on("agent_before_settle", async (event, ctx) => {
		if (!config.autoContinue || !sessionActive) return undefined;
		if (event.outcome !== "completed") return undefined;
		if (consecutiveContinues >= MAX_CONSECUTIVE_CONTINUES) {
			sessionActive = false;
			return undefined;
		}
		const mcpUrl = resolveMcpUrl(config);
		const sessionId = ctx.sessionManager.getSessionId();
		if (!mcpUrl || !sessionId) return undefined;

		const out = await callHookTool(mcpUrl, "stop", sessionId);
		if (!out) return undefined;

		const specific =
			out.hookSpecificOutput && typeof out.hookSpecificOutput === "object"
				? (out.hookSpecificOutput as Record<string, unknown>)
				: null;
		const keepPlaying = typeof specific?.additionalContext === "string" ? specific.additionalContext.trim() : "";
		if (!keepPlaying) {
			sessionActive = false;
			consecutiveContinues = 0;
			return undefined;
		}

		consecutiveContinues += 1;
		return {
			entries: [
				...event.entries,
				{
					type: "custom_message",
					customType: "cwagent-keep-playing",
					content: keepPlaying,
					display: false,
				},
			],
			continue: true,
		};
	});
}
