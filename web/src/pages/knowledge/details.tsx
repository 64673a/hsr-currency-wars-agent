// 知识库条目的列表徽标、摘要行和详情(抽屉内容)。
import { useState, type ReactNode } from 'react';

import { Alert } from '@/components/arc/alert/alert';
import { Badge, type BadgeColor } from '@/components/arc/badge/badge';
import { CopyButton } from '@/components/arc/copy-button/copy-button';
import SegmentedControl from '@/components/arc/segmented-control/segmented-control';
import type { Item } from '@/lib/api';

import styles from './knowledge.module.css';

// 费用沿用游戏里的颜色梯度:白、绿、蓝、紫、金,7 费阿哈单独一色
const COST_COLOR: Record<number, BadgeColor | undefined> = { 2: 'teal', 3: 'sky', 4: 'violet', 5: 'amber', 7: 'rose' };
const QUALITY_COLOR: Record<string, BadgeColor | undefined> = { 金色: 'amber', 棱彩: 'orchid' };
const SKILL_TYPE_COLOR: Record<string, BadgeColor | undefined> = {
  战技: 'sky',
  终结技: 'amber',
  天赋: 'teal',
  固有行迹: 'teal',
  欢愉技: 'orchid',
  忆灵技: 'violet',
  忆灵天赋: 'violet',
};

function Chips({ items, color }: { items?: string[]; color?: BadgeColor }) {
  if (!items?.length) return null;
  return (
    <span className={styles.chips}>
      {items.map((t) => (
        <Badge key={t} size="sm" color={color}>
          {t}
        </Badge>
      ))}
    </span>
  );
}

export function RowBadges({ kind, it }: { kind: string; it: Item }) {
  return (
    <>
      {kind === 'roles' && (
        <Badge size="sm" color={COST_COLOR[it.cost]}>
          {it.cost} 费
        </Badge>
      )}
      {kind === 'augments' && (
        <Badge size="sm" color={QUALITY_COLOR[it.quality]}>
          {it.quality}
        </Badge>
      )}
      {it.flow && (
        <Badge size="sm" tone="warning">
          改变流程
        </Badge>
      )}
      {it.support_hard && (
        <Badge size="sm" tone="info">
          适合高难
        </Badge>
      )}
      {kind === 'guides' && it.emblem && <Badge size="sm" color="violet">星徽</Badge>}
      {kind === 'guides' && it.sub_expired && <Badge size="sm" tone="warning">本期已过期</Badge>}
      {it.unused && <Badge size="sm">本赛季未使用</Badge>}
      {kind === 'companions' && !it.verified && <Badge size="sm">未核实</Badge>}
      {kind === 'affixes' && it.origin && <Badge size="sm" color={it.origin === '公共' ? 'teal' : undefined}>{it.origin}</Badge>}
      {kind === 'affixes' && it.seen_count > 1 && <Badge size="sm">{it.seen_count} 次</Badge>}
    </>
  );
}

/** 有使用次数的给使用次数,没有的给收藏数 */
function guidePopularity(it: Item): string {
  const uses = Number(it.use_count ?? 0);
  return uses > 0 ? `${uses.toLocaleString('zh-CN')} 人使用` : `${Number(it.favour ?? 0).toLocaleString('zh-CN')} 收藏`;
}

export function summaryLine(kind: string, it: Item): string {
  switch (kind) {
    case 'roles':
      return `${it.position} · ${it.traits.join('、')}`;
    case 'traits':
      return `${it.type}羁绊 · ${it.members} 名成员` + (it.thresholds?.length ? ` · ${it.thresholds.join(' / ')} 人激活` : '');
    case 'equipment':
      return it.category + (it.recipes?.length ? ` · ${it.recipes.join(' 或 ')}` : '');
    case 'guides':
      return `${guidePopularity(it)} · ${it.key_traits.join(' ')}` + (it.carries.length ? ` · 主 C ${it.carries.join('、')}` : '');
    default:
      return it.desc ?? '';
  }
}

function Head({ d, sub }: { d: Item; sub: ReactNode }) {
  return (
    <div className={styles.detailHead}>
      {d.icon && <img className={styles.detailIcon} src={d.icon} alt="" />}
      <p className={styles.detailSub}>{sub}</p>
    </div>
  );
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className={styles.block}>
      <h4 className={styles.blockTitle}>{title}</h4>
      {children}
    </section>
  );
}

function Text({ children }: { children: ReactNode }) {
  return <p className={styles.text}>{children}</p>;
}

function Flow({ d }: { d: Item }) {
  if (!d.flow && !d.effects?.length) return null;
  return (
    <>
      {d.flow && <Alert tone="warning" title="会改变对局流程" />}
      {d.effects?.length > 0 && (
        <Block title="效果标签">
          <Chips items={d.effects} />
        </Block>
      )}
    </>
  );
}

interface SkillNumItem {
  type?: string;
  name: string;
  desc: string;
  cond?: string;
  trial_level?: number;
}

interface SkillNumbers {
  stars?: number[];
  star_stats?: string;
  front?: SkillNumItem[];
  back?: SkillNumItem[];
}

const SLASH_NUM_RE = /\d+(?:\.\d+)?%?(?:\/\d+(?:\.\d+)?%?)+/g;

/** 把「生命增幅+0%/30%/60%/90%、速度增幅+0%/10%/20%/30%」拆成属性项。 */
function parseStarStats(raw?: string): { name: string; value: string }[] {
  if (!raw) return [];
  return raw
    .split('、')
    .map((s) => s.trim())
    .filter(Boolean)
    .map((part) => {
      const m = part.match(/^([^+-]+)([+-].*)$/);
      return m ? { name: m[1].trim(), value: m[2].trim() } : { name: part, value: '' };
    });
}

/** 识别按星级分行的技能描述(1星:...\n2星:...)。 */
function parseStarBlocks(desc: string): { star: number; text: string }[] | null {
  if (!/^\d+星:/.test(desc)) return null;
  const blocks: { star: number; text: string }[] = [];
  for (const chunk of desc.split(/(?=^\d+星:)/m)) {
    const m = chunk.match(/^(\d+)星:([\s\S]*)$/);
    if (m) blocks.push({ star: Number(m[1]), text: m[2].trim() });
  }
  return blocks.length > 0 ? blocks : null;
}

/** 渲染含星级斜杠数值的文本:选中单星时取对应星级值,选全部时高亮整段数值。 */
function renderStarText(text: string, starIndex: number, starCount: number): ReactNode {
  if (!text || starCount < 2) return text;
  const nodes: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(SLASH_NUM_RE)) {
    const idx = m.index ?? 0;
    const prev = idx > 0 ? text[idx - 1] : '';
    const token = m[0];
    const parts = token.split('/');
    const samePct = parts.every((p) => p.endsWith('%') === parts[0].endsWith('%'));
    if (prev === '.' || prev === '/' || parts.length !== starCount || !samePct) continue;
    if (idx > last) nodes.push(text.slice(last, idx));
    const shown = starIndex >= 0 ? parts[starIndex] : token;
    nodes.push(
      <span key={idx} className={styles.starNum}>
        {shown}
      </span>,
    );
    last = idx + token.length;
  }
  if (last === 0) return text;
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

function SkillCard({ s, starIndex, selectedStar, starCount }: { s: SkillNumItem; starIndex: number; selectedStar: number | null; starCount: number }) {
  const starBlocks = parseStarBlocks(s.desc);
  const pickedBlock = starBlocks && selectedStar !== null ? starBlocks.find((b) => b.star === selectedStar) ?? starBlocks[0] : null;
  return (
    <article className={styles.skillCard}>
      <div className={styles.skillHead}>
        {s.type && (
          <Badge size="sm" color={SKILL_TYPE_COLOR[s.type]}>
            {s.type}
          </Badge>
        )}
        <span className={styles.skillName}>{s.name}</span>
        {s.trial_level != null && <Badge size="sm">试用 Lv.{s.trial_level}</Badge>}
      </div>
      {s.cond && <p className={styles.skillCond}>{renderStarText(s.cond, starIndex, starCount)}</p>}
      {starBlocks ? (
        pickedBlock ? (
          <p className={styles.text}>{pickedBlock.text}</p>
        ) : (
          <div className={styles.steps}>
            {starBlocks.map((b) => (
              <div key={b.star} className={styles.step}>
                <span className={styles.stepKey}>{b.star} 星</span>
                <span className={styles.stepText}>{b.text}</span>
              </div>
            ))}
          </div>
        )
      ) : (
        <p className={styles.text}>{renderStarText(s.desc, starIndex, starCount)}</p>
      )}
    </article>
  );
}

function Role({ d }: { d: Item }) {
  const sn = d.skill_numbers as SkillNumbers | undefined;
  const stars = sn?.stars ?? [];
  const front = sn?.front ?? [];
  const back = sn?.back ?? [];
  const hasBoth = front.length > 0 && back.length > 0;
  const [starVal, setStarVal] = useState('all');
  const [side, setSide] = useState<'front' | 'back'>(front.length > 0 ? 'front' : 'back');

  const selectedStar = starVal === 'all' ? null : Number(starVal);
  const starIndex = selectedStar === null ? -1 : stars.indexOf(selectedStar);
  const starStats = parseStarStats(sn?.star_stats);
  const activeSkills = side === 'front' ? front : back;

  return (
    <>
      <Head d={d} sub={`${d.cost} 费 · ${d.position}${d.hidden ? ' · 隐藏角色' : ''}`} />
      <dl className={styles.kv}>
        <dt>羁绊</dt>
        <dd>
          <Chips items={d.traits.map((t: any) => t.name)} color="violet" />
        </dd>
        <dt>定位</dt>
        <dd>{d.tags.join('、') || '—'}</dd>
      </dl>

      {sn && (front.length > 0 || back.length > 0) ? (
        <>
          {stars.length > 1 && (
            <div className={styles.roleBar}>
              <SegmentedControl
                label="星级"
                value={starVal}
                onValueChange={setStarVal}
                options={[
                  { value: 'all', label: '全部' },
                  ...stars.map((st) => ({ value: String(st), label: `${st} 星` })),
                ]}
              />
            </div>
          )}

          {starStats.length > 0 && (
            <Block title="升星属性">
              <div className={styles.statGrid}>
                {starStats.map((st) => (
                  <div key={st.name} className={styles.statCell}>
                    <span className={styles.statName}>{st.name}</span>
                    <span className={styles.statValue}>{renderStarText(st.value, starIndex, stars.length)}</span>
                  </div>
                ))}
              </div>
            </Block>
          )}

          {hasBoth ? (
            <section className={styles.block}>
              <SegmentedControl
                label="站位技能"
                value={side}
                onValueChange={(v) => setSide(v as 'front' | 'back')}
                options={[
                  { value: 'front', label: '前台技能', accessory: <span className={styles.sideCount}>{front.length}</span> },
                  { value: 'back', label: '后台技能', accessory: <span className={styles.sideCount}>{back.length}</span> },
                ]}
              />
              <div className={styles.skillList}>
                {activeSkills.map((s, i) => (
                  <SkillCard key={`${side}-${i}-${s.name}`} s={s} starIndex={starIndex} selectedStar={selectedStar} starCount={stars.length} />
                ))}
              </div>
            </section>
          ) : (
            <Block title={front.length > 0 ? '前台技能' : '后台技能'}>
              <div className={styles.skillList}>
                {activeSkills.map((s, i) => (
                  <SkillCard key={`${side}-${i}-${s.name}`} s={s} starIndex={starIndex} selectedStar={selectedStar} starCount={stars.length} />
                ))}
              </div>
            </Block>
          )}
        </>
      ) : (
        d.skills.map((s: any) => (
          <Block key={s.position} title={`${s.position}技能:${s.name}`}>
            <div className={styles.steps}>
              {s.stars.map((st: any) => (
                <div key={st.star} className={styles.step}>
                  <span className={styles.stepKey}>{st.star} 星</span>
                  <span>{st.desc}</span>
                </div>
              ))}
            </div>
          </Block>
        ))
      )}
    </>
  );
}

function Trait({ d }: { d: Item }) {
  return (
    <>
      <Head d={d} sub={`${d.type}羁绊 · ${d.members.length} 名成员`} />
      {d.unused && <Alert tone="info" title="本赛季没有角色拥有这个羁绊" />}
      {d.desc && <Text>{d.desc}</Text>}
      {d.layers.length > 0 && (
        <Block title="档位">
          <div className={styles.steps}>
            {d.layers.map((l: any) => (
              <div key={l.count} className={styles.step}>
                <span className={styles.stepKey}>{l.count} 人</span>
                <span>{l.desc}</span>
              </div>
            ))}
          </div>
        </Block>
      )}
      {d.remarks.length > 0 && (
        <Block title="术语">
          {d.remarks.map((r: string) => (
            <Text key={r}>{r}</Text>
          ))}
        </Block>
      )}
      {d.members.length > 0 && (
        <Block title="成员">
          <Chips items={d.members.map((m: any) => `${m.name} · ${m.cost} 费`)} />
        </Block>
      )}
    </>
  );
}

function Equipment({ d }: { d: Item }) {
  return (
    <>
      <Head d={d} sub={d.category + (d.intrinsic_role ? ` · ${d.intrinsic_role}的固有装备` : '')} />
      {d.properties.length > 0 && (
        <dl className={styles.kv}>
          {d.properties.map((p: any) => (
            <div key={p.name} style={{ display: 'contents' }}>
              <dt>{p.name}</dt>
              <dd>{p.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {d.desc && <Text>{d.desc}</Text>}
      {d.recipes.length > 0 && (
        <Block title="配方">
          {d.recipes.map((r: any, i: number) => (
            <Text key={i}>
              {r.a_name} + {r.b_name}
            </Text>
          ))}
        </Block>
      )}
      {d.used_in.length > 0 && (
        <Block title="可以合成">
          <div className={styles.steps}>
            {d.used_in.map((u: any, i: number) => (
              <div key={i} className={styles.step}>
                <span className={styles.stepKey}>+</span>
                <span>
                  {u.with_name} → {u.name}
                </span>
              </div>
            ))}
          </div>
        </Block>
      )}
    </>
  );
}

function Simple({ d, sub }: { d: Item; sub: string }) {
  return (
    <>
      <Head d={d} sub={sub} />
      {d.desc && <Text>{d.desc}</Text>}
      <Flow d={d} />
      {d.suitable_roles?.length > 0 && (
        <Block title="适用角色">
          <Chips items={d.suitable_roles.map((r: any) => r.name)} />
        </Block>
      )}
      {d.tags?.length > 0 && (
        <Block title="标签">
          <Chips items={d.tags} />
        </Block>
      )}
    </>
  );
}

function Companion({ d }: { d: Item }) {
  const sub = [d.type, d.origin === '本机' ? '本机记录' : '公共档案', d.verified ? '已核实' : '未核实', d.seen_count ? `遇到 ${d.seen_count} 次` : '']
    .filter(Boolean)
    .join(' · ');
  return (
    <>
      <Head d={d} sub={sub} />
      {d.desc && <Text>{d.desc}</Text>}
      {d.flow_effects?.length > 0 && (
        <Block title="对流程的影响">
          {d.flow_effects.map((f: string) => (
            <Text key={f}>{f}</Text>
          ))}
        </Block>
      )}
      <Block title="来源">
        <Text>{d.source}</Text>
      </Block>
    </>
  );
}

function Board({ units }: { units: any[] }) {
  if (!units.length) return <Text>—</Text>;
  return (
    <div className={styles.board}>
      {units.map((u, i) =>
        typeof u === 'string' ? (
          <span key={i} className={styles.unit}>
            {u}
          </span>
        ) : (
          <span key={i} className={`${styles.unit} ${u.carry ? styles.unitCarry : ''}`}>
            <span>
              {u.name}
              {u.star > 1 ? ` · ${u.star} 星` : ''}
            </span>
            <span className={styles.unitMeta}>
              {u.cost} 费{u.carry ? ' · 主 C' : ''}
            </span>
            {u.equipment?.length > 0 && <span className={styles.unitMeta}>{u.equipment.join('、')}</span>}
          </span>
        ),
      )}
    </div>
  );
}

function Guide({ d }: { d: Item }) {
  return (
    <>
      <Head d={{ ...d, name: d.title }}
        sub={[guidePopularity(d), `作者 ${d.author}`, d.game_version && `${d.game_version} 版本`, d.edited && `${d.edited} 更新`]
          .filter(Boolean).join(' · ')} />
      <dl className={styles.kv}>
        <dt>主 C</dt>
        <dd>{d.carries.join('、') || '—'}</dd>
        <dt>核心羁绊</dt>
        <dd>
          <Chips items={d.key_traits.map((t: any) => `${t.count} ${t.name}`)} color="violet" />
        </dd>
        {d.emblems?.length > 0 && (
          <>
            <dt>星徽</dt>
            <dd>
              <Chips items={d.emblems} color="violet" />
            </dd>
          </>
        )}
        {d.sub_expired && (
          <>
            <dt>本期已过期</dt>
            <dd>{d.expired_items?.length ? `失效:${d.expired_items.join('、')}` : '部分内容可能已失效'}</dd>
          </>
        )}
        <dt>节奏</dt>
        <dd>{d.tempo_labels.join('、') || '—'}</dd>
        <dt>适配环境</dt>
        <dd>{d.environments.join('、') || '—'}</dd>
        <dt>推荐策略</dt>
        <dd>{d.recommended_augments.join('、') || '—'}</dd>
        <dt>合成顺序</dt>
        <dd>{d.equip_order.compose.join(' → ') || '—'}</dd>
        <dt>攻略码</dt>
        <dd>
          {d.share_code ? (
            <span className={styles.code}>
              <span>{d.share_code}</span>
              <CopyButton value={d.share_code} label="复制攻略码" iconOnly />
            </span>
          ) : (
            '—'
          )}
        </dd>
      </dl>
      {d.description && (
        <Block title="作者思路">
          <Text>{d.description}</Text>
        </Block>
      )}
      <Block title="成型阵容 · 前台">
        <Board units={d.final_board.front} />
      </Block>
      <Block title="成型阵容 · 后台">
        <Board units={d.final_board.back} />
      </Block>
      <Block title="前期示例">
        <Board units={[...d.example_boards.early.front, ...d.example_boards.early.back]} />
      </Block>
      <Block title="中期示例">
        <Board units={[...d.example_boards.middle.front, ...d.example_boards.middle.back]} />
      </Block>
    </>
  );
}

export function Detail({ kind, d }: { kind: string; d: Item }) {
  const body = (() => {
    switch (kind) {
      case 'roles':
        return <Role d={d} />;
      case 'traits':
        return <Trait d={d} />;
      case 'equipment':
        return <Equipment d={d} />;
      case 'augments':
        return <Simple d={d} sub={`${d.quality_name}投资策略`} />;
      case 'portals':
        return <Simple d={d} sub="投资环境" />;
      case 'spotlights':
        return <Simple d={d} sub="主角光环" />;
      case 'companions':
        return <Companion d={d} />;
      case 'guides':
        return <Guide d={d} />;
      default:
        return null;
    }
  })();
  return <div className={styles.detail}>{body}</div>;
}
