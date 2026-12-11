// 攻略池:同步来的官方攻略逐篇勾选入池或排除,模型只看池里的。本机勾选优先于随程序发布的公共精选表。
import { useCallback, useEffect, useMemo, useState } from 'react';

import { Alert } from '@/components/arc/alert/alert';
import { Badge } from '@/components/arc/badge/badge';
import { Button } from '@/components/arc/button/button';
import { Checkbox } from '@/components/arc/checkbox/checkbox';
import { Drawer, DrawerContent } from '@/components/arc/drawer/drawer';
import EmptyState from '@/components/arc/empty-state/empty-state';
import { Input } from '@/components/arc/input/input';
import { Pagination } from '@/components/arc/pagination/pagination';
import { SearchField } from '@/components/arc/search-field/search-field';
import SegmentedControl from '@/components/arc/segmented-control/segmented-control';
import { Skeleton } from '@/components/arc/skeleton/skeleton';
import { api, enc, errorText, type GuidePool, type GuidePoolRow, type Item } from '@/lib/api';
import page from '@/lib/page.module.css';

import { Detail } from './details';
import styles from './knowledge.module.css';

const PAGE_SIZE = 30;
const STATUS_NAME: Record<GuidePoolRow['status'], string> = { pool: '入池', pending: '待审', out: '已排除' };
const STATUS_TONE = { pool: 'success', pending: 'warning', out: 'neutral' } as const;
type Pick = 'pool' | 'out' | null;

const num = (n: number) => n.toLocaleString('zh-CN');

function hint(r: GuidePoolRow): string {
  return [
    r.carries.length ? `主 C ${r.carries.join('、')}` : '',
    r.author,
    r.published && `${r.published.slice(5)} 发布`,
    `近期使用 ${num(r.use_count)}`,
    `收藏 ${num(r.favour)}`,
    r.note,
  ]
    .filter(Boolean)
    .join(' · ');
}

export default function GuidePanel({ syncedAt }: { syncedAt?: string }) {
  const [data, setData] = useState<GuidePool | null>(null);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState<'pool' | 'pending' | 'out' | 'all'>('pool');
  const [q, setQ] = useState('');
  const [pageNo, setPageNo] = useState(1);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState('');
  const [open, setOpen] = useState<{ row: GuidePoolRow; detail: Item | null } | null>(null);
  const [note, setNote] = useState('');

  const reload = useCallback(async () => {
    try {
      setData(await api<GuidePool>('/api/guide-pool'));
      setError('');
    } catch (e) {
      setError(errorText(e));
    }
  }, []);
  useEffect(() => {
    reload();
  }, [reload, syncedAt]);

  const items = data?.items ?? [];
  const counts = useMemo(() => {
    const c = { pool: 0, pending: 0, out: 0, all: items.length };
    for (const r of items) c[r.status] += 1;
    return c;
  }, [items]);
  const shown = useMemo(() => {
    const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return items.filter((r) => {
      if (filter !== 'all' && r.status !== filter) return false;
      const text = `${r.title} ${r.carries.join(' ')} ${r.author} ${r.key_traits.join(' ')}`.toLowerCase();
      return words.every((w) => text.includes(w));
    });
  }, [items, filter, q]);
  const pageCount = Math.max(1, Math.ceil(shown.length / PAGE_SIZE));
  const rows = shown.slice((pageNo - 1) * PAGE_SIZE, pageNo * PAGE_SIZE);
  const suggested = filter === 'pending' ? shown.filter((r) => r.suggest) : [];
  const selectedRows = items.filter((r) => selected.has(r.id));
  const allShownSelected = shown.length > 0 && shown.every((r) => selected.has(r.id));

  async function pick(ids: string[], value: Pick, noteText?: string) {
    setBusy(value ?? 'reset');
    try {
      setData(await api<GuidePool>('/api/guide-pool', { method: 'POST', body: { ids, pick: value, note: noteText ?? null } }));
      setSelected(new Set());
      setError('');
      return true;
    } catch (e) {
      setError(errorText(e));
      return false;
    } finally {
      setBusy('');
    }
  }

  function toggle(id: string, on: boolean) {
    setSelected((s) => {
      const next = new Set(s);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  async function show(row: GuidePoolRow) {
    setNote(row.note);
    setOpen({ row, detail: null });
    try {
      const detail = await api<Item>(`/api/knowledge/guides/${enc(row.id)}`);
      setOpen((o) => (o && o.row.id === row.id ? { row, detail } : o));
    } catch (e) {
      setError(errorText(e));
    }
  }

  async function decide(value: Pick) {
    if (!open) return;
    const ok = await pick([open.row.id], value, value === null ? undefined : note);
    if (ok) setOpen(null);
  }

  const options = [
    { value: 'pool', label: `攻略池 ${counts.pool}` },
    { value: 'pending', label: `待审 ${counts.pending}` },
    { value: 'out', label: `已排除 ${counts.out}` },
    { value: 'all', label: `全部 ${counts.all}` },
  ];
  return (
    <div className={page.section}>
      <div className={styles.memoryBar}>
        <SegmentedControl
          label="按状态筛选"
          options={options}
          value={filter}
          onValueChange={(v) => {
            setFilter(v as typeof filter);
            setPageNo(1);
            setSelected(new Set());
          }}
        />
        <div className={`${styles.poolSearch} ${page.quietLabel}`}>
          <SearchField
            label="搜索攻略"
            placeholder="标题、主 C、作者、羁绊"
            value={q}
            onValueChange={(v) => {
              setQ(v);
              setPageNo(1);
            }}
          />
        </div>
      </div>
      {data?.fallback && counts.all > 0 && (
        <Alert tone="warning" title={`攻略池不到 ${data.min_pool} 篇`}>
          模型还会用自动筛选的攻略。
        </Alert>
      )}
      {error && <Alert tone="danger" title="操作失败">{error}</Alert>}

      {shown.length > 0 && (
        <div className={styles.poolBar}>
          <Checkbox
            label={selected.size ? `已选 ${selected.size} 篇` : '全选'}
            checked={allShownSelected ? true : selected.size ? 'indeterminate' : false}
            onCheckedChange={(v) => setSelected(v === true ? new Set(shown.map((r) => r.id)) : new Set())}
          />
          <div className={styles.memoryActions}>
            {selected.size === 0 && suggested.length > 0 && (
              <Button size="sm" variant="ghost" onClick={() => setSelected(new Set(suggested.map((r) => r.id)))}>
                选中建议排除的 {suggested.length} 篇
              </Button>
            )}
            {selected.size > 0 && (
              <>
                {selectedRows.some((r) => r.source === '本机') && (
                  <Button size="sm" variant="ghost" loading={busy === 'reset'} onClick={() => pick([...selected], null)}>
                    恢复默认
                  </Button>
                )}
                {selectedRows.some((r) => r.status !== 'out') && (
                  <Button size="sm" variant="secondary" loading={busy === 'out'} onClick={() => pick([...selected], 'out')}>
                    排除
                  </Button>
                )}
                {selectedRows.some((r) => r.status !== 'pool') && (
                  <Button size="sm" variant="secondary" loading={busy === 'pool'} onClick={() => pick([...selected], 'pool')}>
                    加入攻略池
                  </Button>
                )}
              </>
            )}
          </div>
        </div>
      )}

      {data === null ? (
        <Skeleton lines={6} />
      ) : shown.length === 0 ? (
        <EmptyState
          title={!data.synced ? '知识库还是空的' : q ? '没有匹配的攻略' : '这里没有攻略'}
          description={!data.synced ? '先同步官方数据。' : q ? '换个关键词试试。' : ''}
        />
      ) : (
        <div className={page.group}>
          {rows.map((r) => (
            <div key={r.id} className={`${page.row} ${styles.poolRow}`}>
              <Checkbox aria-label={`选择 ${r.title}`} checked={selected.has(r.id)} onCheckedChange={(v) => toggle(r.id, v === true)} />
              <button type="button" className={`${page.rowButton} ${styles.poolRowText}`} onClick={() => show(r)}>
                <span className={page.rowText}>
                  <span className={page.rowTitle}>
                    {r.code && <span className={styles.poolCode}>{r.code}</span>}
                    {r.title}
                    {filter === 'all' && (
                      <Badge size="sm" tone={STATUS_TONE[r.status]} dot>
                        {STATUS_NAME[r.status]}
                      </Badge>
                    )}
                    {r.source === '本机' && <Badge size="sm" tone="info">本机</Badge>}
                    {r.trusted && r.status === 'pending' && <Badge size="sm" color="teal">信任作者</Badge>}
                    {r.suggest && <Badge size="sm" tone="warning">建议排除:{r.suggest}</Badge>}
                    {r.emblem && <Badge size="sm" color="violet">星徽</Badge>}
                    {r.sub_expired && <Badge size="sm" tone="warning">本期已过期</Badge>}
                  </span>
                  <span className={page.rowHint}>{hint(r)}</span>
                </span>
              </button>
            </div>
          ))}
        </div>
      )}
      {pageCount > 1 && (
        <div className={styles.pager}>
          <Pagination page={pageNo} pageCount={pageCount} onPageChange={setPageNo} label="攻略分页" />
        </div>
      )}

      <Drawer open={!!open} onOpenChange={(o) => !o && setOpen(null)}>
        {open && (
          <DrawerContent title={open.row.title} description={STATUS_NAME[open.row.status]} side="right">
            <div className={styles.poolDecide}>
              <Input
                label="备注"
                placeholder={open.row.status === 'out' ? '低难占位' : '全试用可玩;刚需风堇'}
                value={note}
                maxLength={200}
                onChange={(e) => setNote(e.target.value)}
              />
              <div className={page.actions}>
                {open.row.source === '本机' && (
                  <Button size="sm" variant="ghost" loading={busy === 'reset'} onClick={() => decide(null)}>
                    恢复默认
                  </Button>
                )}
                <Button size="sm" variant="secondary" loading={busy === 'out'} onClick={() => decide('out')}>
                  {open.row.status === 'out' ? '保存' : '排除'}
                </Button>
                <Button size="sm" variant="secondary" loading={busy === 'pool'} onClick={() => decide('pool')}>
                  {open.row.status === 'pool' ? '保存' : '加入攻略池'}
                </Button>
              </div>
            </div>
            {open.detail ? <Detail kind="guides" d={open.detail} /> : <Skeleton lines={8} />}
          </DrawerContent>
        )}
      </Drawer>
    </div>
  );
}
