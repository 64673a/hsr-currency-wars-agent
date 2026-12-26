import { useCallback, useEffect, useRef, useState } from 'react';

import { Alert } from '@/components/arc/alert/alert';
import { Button } from '@/components/arc/button/button';
import { Checkbox } from '@/components/arc/checkbox/checkbox';
import { Combobox } from '@/components/arc/combobox/combobox';
import { CopyButton } from '@/components/arc/copy-button/copy-button';
import { Input } from '@/components/arc/input/input';
import { NumberField } from '@/components/arc/number-field/number-field';
import { Select } from '@/components/arc/select/select';
import { Skeleton } from '@/components/arc/skeleton/skeleton';
import {
  api, EFFORTS, effortName, enc, errorText, EXTERNAL_AGENT,
  type ExternalAgent, type GuideOption, type ModelProfile, type PlayStatus, type RunSummary, type StopMode,
} from '@/lib/api';
import page from '@/lib/page.module.css';
import { useToast } from '@/lib/toast';

import styles from './play.module.css';
import { LiveView } from './live';
import { RunBadge, RunLine, runProgress, runSetup, shortTime } from './runs';
import { RunViewer } from './viewer';

const POLL_MS = 2000;

/** 开局时不改思考强度,用模型档案里的设置 */
const PROFILE_EFFORT = 'profile';

/** 难度:账号的最高职级,或指定职级加层数(还没解锁时后端按最高职级开局) */
const HIGHEST = '最高职级';
const PICK_RANK = 'rank';
const DIFFICULTY_MODES = [{ value: HIGHEST, label: '最高职级' }, { value: PICK_RANK, label: '指定职级' }];
const RANK = /^A[0-8]-\d{1,2}$/i;

/** 开局表单上次改过的值,存在后端:刷新、换浏览器、打完一局后照旧,外部 agent 用 start_run 开局时也按其中的客户端、录像和攻略;
 *  只记用户改过的项,没改的跟着配置走 */
const PREFS = '/api/play/prefs';
type StartPrefs = { client?: 'local' | 'cloud'; model?: string; effort?: string; difficulty?: string; rounds?: number; guide?: string; record?: boolean; resume?: boolean };

/** 以前存在浏览器里的开局选项:后端还没有时搬过去 */
const LEGACY_KEY = 'cw-start';

function legacyPrefs(): StartPrefs {
  try {
    const v = JSON.parse(localStorage.getItem(LEGACY_KEY) ?? '{}');
    return v && typeof v === 'object' && !Array.isArray(v) ? v : {};
  } catch {
    return {};
  }
}

function dropLegacy() {
  try {
    localStorage.removeItem(LEGACY_KEY);
  } catch {
    // 读不了 localStorage 时也没有旧值
  }
}

/** 依次保存,连着改几次时后发的不会被先发的盖掉;返回存好的全部选项 */
let saving: Promise<unknown> = Promise.resolve();
function savePrefs(patch: StartPrefs): Promise<StartPrefs> {
  const next = saving.then(() => api<StartPrefs>(PREFS, { method: 'PATCH', body: patch }));
  saving = next.catch(() => {});
  return next;
}

async function loadPrefs(): Promise<StartPrefs> {
  const legacy = legacyPrefs();
  let saved: StartPrefs;
  try {
    saved = await api<StartPrefs>(PREFS);
  } catch {
    return legacy;
  }
  if (Object.keys(saved).length || !Object.keys(legacy).length) {
    dropLegacy();
    return saved;
  }
  try {
    const moved = await savePrefs(legacy);
    dropLegacy();
    return moved;
  } catch {
    return legacy;   // 后端不收时这次先用本地的,下次打开再搬
  }
}

/** 外部 agent 用的模型和思考强度:用户给每个连上来过的 agent 填,离开输入框时保存;还没有 agent 连上来过时不显示 */
function ExternalAgentFields() {
  const [agents, setAgents] = useState<ExternalAgent[]>([]);
  const [name, setName] = useState('');
  const [draft, setDraft] = useState({ model: '', effort: '' });
  const [error, setError] = useState('');

  useEffect(() => {
    const load = () => api<ExternalAgent[]>('/api/external-agents').then(setAgents).catch(() => {});
    load();
    const t = window.setInterval(load, POLL_MS);
    return () => window.clearInterval(t);
  }, []);

  const current = agents.find((a) => a.name === name);

  const pick = useCallback((agent: ExternalAgent) => {
    setName(agent.name);
    setDraft({ model: agent.model, effort: agent.effort });
    setError('');
  }, []);

  // 默认选最近连上来的;列表刷新时不动正在填的内容
  useEffect(() => {
    if (!current && agents.length) pick(agents[0]);
  }, [agents, current, pick]);

  const save = async () => {
    const body = { model: draft.model.trim(), effort: draft.effort.trim() };
    if (!current || (body.model === current.model && body.effort === current.effort)) return;
    try {
      const saved = await api<ExternalAgent>(`/api/external-agents/${enc(name)}`, { method: 'PUT', body });
      setAgents((list) => list.map((a) => (a.name === saved.name ? saved : a)));
      setError('');
    } catch (e) {
      setError(errorText(e));
    }
  };

  if (!current) return null;
  return (
    <>
      <Select label="agent" options={agents.map((a) => ({ value: a.name, label: a.name }))} value={name}
        onValueChange={(v) => pick(agents.find((a) => a.name === v) ?? current)} />
      <div className={page.fields2}>
        <Input label="模型 ID" placeholder="claude-opus-5-5" value={draft.model} error={error || undefined}
          onChange={(e) => setDraft({ ...draft, model: e.target.value })} onBlur={save} />
        <Input label="思考强度" placeholder="high" value={draft.effort}
          onChange={(e) => setDraft({ ...draft, effort: e.target.value })} onBlur={save} />
      </div>
    </>
  );
}

/** 开局表单(右栏) */
function StartForm({ onChange }: { onChange: () => void }) {
  const [models, setModels] = useState<ModelProfile[]>([]);
  const [client, setClient] = useState<'local' | 'cloud'>('local');
  const [openingCloud, setOpeningCloud] = useState(false);
  const [cloudError, setCloudError] = useState('');
  const [model, setModel] = useState('');
  const [effort, setEffort] = useState(PROFILE_EFFORT);
  const [difficulty, setDifficulty] = useState('');
  const [lastRank, setLastRank] = useState('A8-1');   // 切到最高职级再切回来,还是原来填的职级
  const [rounds, setRounds] = useState(1);
  const [guides, setGuides] = useState<GuideOption[]>([]);
  const [guide, setGuide] = useState('');
  const [record, setRecord] = useState(false);
  const [resume, setResume] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saveError, setSaveError] = useState('');

  useEffect(() => {
    const prefs = loadPrefs();
    Promise.all([api<ModelProfile[]>('/api/models'), api<{ roles: Record<string, string | null>; agent: { difficulty: string; resume?: boolean } }>('/api/config'), prefs])
      .then(([ms, cfg, saved]) => {
        setModels(ms);
        setClient(saved.client === 'cloud' ? 'cloud' : 'local');
        // 存下的值不再有效(档案删了、档位改了)就用配置里的默认
        const names = [...ms.map((m) => m.name), EXTERNAL_AGENT];
        const efforts: string[] = [PROFILE_EFFORT, ...EFFORTS.map((e) => e.value)];
        setModel(saved.model && names.includes(saved.model) ? saved.model : (cfg.roles.tactical ?? cfg.roles.default ?? ms[0]?.name ?? EXTERNAL_AGENT));
        setEffort(saved.effort && efforts.includes(saved.effort) ? saved.effort : PROFILE_EFFORT);
        const d = typeof saved.difficulty === 'string' ? saved.difficulty : cfg.agent.difficulty;
        setDifficulty(d);
        if (RANK.test(d.trim())) setLastRank(d.trim());
        setRounds(Number.isInteger(saved.rounds) && saved.rounds! >= 1 && saved.rounds! <= 50 ? saved.rounds! : 1);
        setRecord(saved.record === true);
        setResume(typeof saved.resume === 'boolean' ? saved.resume : cfg.agent.resume !== false);
      })
      .catch((e) => setError(errorText(e)));
    // 知识库没同步时没有攻略,不显示这一项;存下的攻略重新同步后没了就不指定
    Promise.all([api<GuideOption[]>('/api/guides'), prefs])
      .then(([gs, { guide: saved }]) => {
        setGuides(gs);
        setGuide(saved && gs.some((g) => g.id === saved) ? saved : '');
      })
      .catch(() => {});
  }, []);

  const save = (patch: StartPrefs) => {
    savePrefs(patch).then(() => setSaveError(''), (e) => setSaveError(errorText(e)));
  };
  const pickModel = (v: string) => {
    setModel(v);
    save({ model: v });
  };
  const pickEffort = (v: string) => {
    setEffort(v);
    save({ effort: v });
  };
  const pickDifficulty = (v: string) => {
    setDifficulty(v);
    if (RANK.test(v.trim())) setLastRank(v.trim());
    save({ difficulty: v });
  };
  const pickDifficultyMode = (v: string) => pickDifficulty(v === HIGHEST ? HIGHEST : lastRank);
  const pickRounds = (v: number) => {
    setRounds(v);
    save({ rounds: v });
  };
  const pickGuide = (v: string) => {
    setGuide(v);
    save({ guide: v });
  };
  const pickRecord = (v: boolean) => {
    setRecord(v);
    save({ record: v });
  };
  const pickResume = (v: boolean) => {
    setResume(v);
    save({ resume: v });
  };
  const pickClient = (v: string) => {
    const next = v === 'cloud' ? 'cloud' : 'local';
    setClient(next);
    setCloudError('');
    save({ client: next });
  };
  const openCloud = async () => {
    setOpeningCloud(true);
    setCloudError('');
    try {
      await api('/api/cloud/open', { method: 'POST' });
      pickClient('cloud');
    } catch (e) {
      setCloudError(errorText(e));
    } finally {
      setOpeningCloud(false);
    }
  };

  const highest = difficulty.trim() === HIGHEST || difficulty.trim() === 'highest';
  const rankError = !highest && difficulty.trim() && !RANK.test(difficulty.trim()) ? '写成 A8-1 这样' : undefined;
  const profileEffort = effortName(models.find((m) => m.name === model)?.reasoning_effort);
  const mcp = `${window.location.origin}/mcp`;

  const start = async () => {
    setBusy(true);
    setError('');
    try {
      const override = model !== EXTERNAL_AGENT && effort !== PROFILE_EFFORT ? effort : null;
      await api('/api/play/start', { method: 'POST', body: { client, model: model || null, effort: override, difficulty: difficulty.trim() || null, rounds, guide: guide || null, record, resume } });
      onChange();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`${page.fields} ${styles.form}`}>
      <Select label="游戏客户端" options={[{ value: 'local', label: '本地客户端' }, { value: 'cloud', label: '云·星穹铁道' }]}
        value={client} onValueChange={pickClient} />
      {client === 'cloud' && <Button variant="secondary" onClick={openCloud} loading={openingCloud}>打开云游戏</Button>}
      {cloudError && <Alert tone="danger" title="打不开云游戏">{cloudError}</Alert>}
      <Select label="模型"
        options={[...models.map((m) => ({ value: m.name, label: m.name })), { value: EXTERNAL_AGENT, label: '外部 agent(MCP)' }]}
        value={model} onValueChange={pickModel} />
      {model === EXTERNAL_AGENT ? (
        <>
          <div className={styles.mcp}>
            <span className={styles.mcpLabel}>MCP 地址</span>
            <span className={styles.mcpValue}>{mcp}</span>
            <CopyButton value={mcp} label="复制" iconOnly variant="plain" />
          </div>
          <ExternalAgentFields />
        </>
      ) : (
        <Select label="思考强度"
          options={[{ value: PROFILE_EFFORT, label: profileEffort ? `档案设置(${profileEffort})` : '档案设置' }, ...EFFORTS]}
          value={effort} onValueChange={pickEffort} />
      )}
      {guides.length > 0 && (
        <Combobox label="攻略" placeholder="不指定" emptyMessage="没有对上的攻略" value={guide} onValueChange={pickGuide}
          options={guides.map((g) => ({ value: g.id, label: `${g.code} ${g.title}`, keywords: [...g.carries, ...g.traits] }))} />
      )}
      <div className={page.fields2}>
        <Select label="难度" options={DIFFICULTY_MODES} value={highest ? HIGHEST : PICK_RANK} onValueChange={pickDifficultyMode} />
        <NumberField label="局数" min={1} max={50} value={rounds} onValueChange={pickRounds} />
        {!highest && (
          <Input label="职级" placeholder="A8-1" value={difficulty} error={rankError} onChange={(e) => pickDifficulty(e.target.value)} />
        )}
      </div>
      <Checkbox label="继续上一局" checked={resume} onCheckedChange={(v) => pickResume(v === true)} />
      <Checkbox label="录像" checked={record} onCheckedChange={(v) => pickRecord(v === true)} />
      {saveError && <Alert tone="danger" title="选项没有保存">{saveError}</Alert>}
      {error && <Alert tone="danger" title="没有开始">{error}</Alert>}
      <Button className={styles.startButton} onClick={start} loading={busy} disabled={!model || openingCloud}>开始对局</Button>
    </div>
  );
}

const STOP_LATER: { value: StopMode; label: string }[] = [
  { value: 'prepare', label: '出战前停止' },
  { value: 'battle', label: '本场结算后停止' },
  { value: 'plane', label: '本面首领结算后停止' },
];

/** 进行中:标题行右边的状态、暂停和继续、预约停止和停止按钮 */
function RunningControls({ status, onChange }: { status: PlayStatus; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const post = async (path: string, body?: unknown) => {
    setBusy(true);
    setError(null);
    try {
      await api(path, { method: 'POST', body });
      onChange();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const send = (mode: StopMode | 'now' | 'cancel') => post('/api/play/stop', { mode });
  const external = status.profile === EXTERNAL_AGENT;
  const later = status.stop_mode
    ? [...STOP_LATER, { value: 'cancel', label: '取消预约' }]
    : STOP_LATER;
  return (
    <div className={styles.controls}>
      {status.paused
        ? <span className={styles.round}>{external && !status.agent.listening ? '已暂停,继续后到 agent 对话里说一声' : '已暂停'}</span>
        : external && status.agent.waiting && <span className={styles.round}>等 agent 回答</span>}
      {status.rounds > 1 && <span className={styles.round}>第 {status.round} / {status.rounds} 局</span>}
      {status.hotkey && !status.paused && <span className={styles.round}>{status.hotkey.replace(/\b\w/g, (c) => c.toUpperCase())} 停止</span>}
      {error && <span className={styles.stopError}>{error}</span>}
      {!status.stopping && (
        <div className={styles.stopLater}>
          <Select label="预约停止" placeholder="预约停止" options={later} value={status.stop_mode ?? ''}
                  disabled={busy} onValueChange={(v) => send(v as StopMode | 'cancel')} />
        </div>
      )}
      {!status.stopping && (status.paused
        ? <Button onClick={() => post('/api/play/resume')} disabled={busy}>继续对局</Button>
        : <Button variant="secondary" onClick={() => post('/api/play/pause')} disabled={busy}>暂停对局</Button>)}
      <Button variant="danger" onClick={() => send('now')} loading={busy || status.stopping}>
        {status.stopping ? (status.stop_note ?? '正在停止') : '停止对局'}
      </Button>
    </div>
  );
}

/** 上一局的结果(右栏),回放在对局记录页 */
function LastRun({ run, error }: { run: RunSummary; error: string | null }) {
  return (
    <section className={styles.last} aria-label="上一局">
      <h2 className={styles.blockTitle}>上一局</h2>
      <div className={styles.lastBody}>
        <span className={styles.runTop}>
          <span className={styles.runTime}>{shortTime(run.started_at)}</span>
          <RunBadge run={run} />
        </span>
        <span className={styles.runMeta}>{runSetup(run)}</span>
        <span className={styles.runMeta}>{runProgress(run)}</span>
      </div>
      {error && <Alert tone="danger" title="出错">{error}</Alert>}
      <Button variant="secondary" size="sm" className={styles.lastButton}
        onClick={() => (window.location.hash = `#/runs?run=${enc(run.id)}`)}>
        查看回放
      </Button>
    </section>
  );
}

export default function PlayPage() {
  const toast = useToast();
  const [status, setStatus] = useState<PlayStatus | null>(null);
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [liveAvailable, setLiveAvailable] = useState(false);
  const wasRunning = useRef(false);

  const refresh = useCallback(() => {
    api<PlayStatus>('/api/play').then(setStatus).catch(() => {});
    api<RunSummary[]>('/api/runs').then(setRuns).catch(() => setRuns([]));
    api<{ available: boolean }>('/api/live').then((r) => setLiveAvailable(r.available)).catch(() => setLiveAvailable(false));
  }, []);

  useEffect(() => {
    refresh();
    const t = window.setInterval(refresh, POLL_MS);
    return () => window.clearInterval(t);
  }, [refresh]);

  // 对局结束时提示一次
  useEffect(() => {
    if (!status) return;
    if (wasRunning.current && !status.running) {
      const why: Record<string, string> = { settlement: '打完了', stopped: '已停止', interrupted: '急停', timeout: '超时', max_steps: '步数用完' };
      toast('对局已结束', status.error ?? (status.result ? why[status.result] ?? status.result : undefined));
    }
    wasRunning.current = status.running;
  }, [status, toast]);

  // 对局页只看进行中的一局;打完回到开局的样子,回放在对局记录页
  const current = runs?.find((r) => r.live) ?? null;
  const last = runs?.find((r) => !r.live) ?? null;
  const running = status?.running ?? false;
  const canStart = Boolean(status?.available) && !running;

  return (
    <div className={`${page.page} ${page.wide} ${page.fill}`}>
      <header className={styles.header}>
        <div className={styles.headerMain}>
          <h1 className={styles.title}>对局</h1>
          {current && <RunLine run={current} />}
        </div>
        {status && running && <RunningControls status={status} onChange={refresh} />}
      </header>

      {runs === null ? (
        <Skeleton className={styles.skeleton} />
      ) : current ? (
        <div className={styles.frame}>
          <RunViewer key={current.id} run={current} liveAvailable={liveAvailable} />
        </div>
      ) : (
        <div className={styles.frame}>
          <div className={styles.idle}>
            <section className={styles.idleStage} aria-label="游戏画面">
              {liveAvailable ? (
                <LiveView />
              ) : (
                <figure className={styles.shot}>
                  <span className={styles.noShot}>没有实时画面</span>
                </figure>
              )}
            </section>
            {(canStart || last) && (
              <aside className={styles.side}>
                {canStart && <StartForm onChange={refresh} />}
                {last && <LastRun run={last} error={status?.run_id === last.id ? status.error : null} />}
              </aside>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
