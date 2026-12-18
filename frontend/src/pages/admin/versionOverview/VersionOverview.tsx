import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ArrowLeft } from 'lucide-react';
import { fetchUspReleaseDetail, fetchUspReleaseVersions, type UspReleaseVersionSummary } from '@/api/uspRelease';
import { loadUspFeaturePreview, type UspFeature } from '../components/uspFeaturePreview';
import { STATIC_DATA } from './staticData';
import {
  FIX_SECTIONS, deriveReleaseSections, normalizeVersionKey, releaseCounts, resolveFirstIndex, sectionCount, seriesOf,
} from './data';
import type { OverviewFeature, RelSection, StaticPage, VersionItem } from './types';
import './VersionOverview.css';

type TabKey = 'versions' | 'compare' | 'pages' | 'features';
const TABS: { key: TabKey; label: string }[] = [
  { key: 'versions', label: '版本' },
  { key: 'compare', label: '对比' },
  { key: 'pages', label: '页面' },
  { key: 'features', label: '功能' },
];
const PRESETS = [
  { key: 'latest', label: '最新一版', a: 'v2.11.1', b: 'v2.11.2' },
  { key: 'minor', label: '2.11 系列', a: 'v2.10.3', b: 'v2.11.2' },
  { key: 'v2', label: 'v2.0 至今', a: 'v2.0.0', b: 'v2.11.2' },
  { key: 'all', label: '全周期', a: 'v1.0.1', b: 'v2.11.2' },
];
const STATIC_VERSIONS = STATIC_DATA.versions;
const PAGES = STATIC_DATA.pages;
const LAST = STATIC_VERSIONS.length - 1;
const staticIdx = (id: string) => STATIC_VERSIONS.findIndex((v) => v.id === id);
const LATEST_IDX = staticIdx(STATIC_DATA.latest_version) >= 0 ? staticIdx(STATIC_DATA.latest_version) : LAST;
const DEFAULT_A = staticIdx('v2.10.3') >= 0 ? staticIdx('v2.10.3') : 0;
const MAX_COMPARE_DETAIL_VERSIONS = 12;

const PAGES_ADD_AT: StaticPage[][] = Array.from({ length: STATIC_VERSIONS.length }, () => []);
const PAGES_DEL_AT: StaticPage[][] = Array.from({ length: STATIC_VERSIONS.length }, () => []);
PAGES.forEach((p) => p.segments.forEach((seg, k) => {
  PAGES_ADD_AT[seg[0]].push(p);
  const next = p.segments[k + 1];
  if (seg[1] + 1 < STATIC_VERSIONS.length && !(next && next[0] === seg[1] + 1)) PAGES_DEL_AT[seg[1] + 1].push(p);
}));

function presentAt(p: StaticPage, i: number): boolean {
  return p.segments.some((s) => i >= s[0] && i <= s[1]);
}
function effSnapIdx(i: number): number {
  for (let k = i; k >= 0; k--) if (STATIC_VERSIONS[k].has_snapshot) return k;
  return -1;
}
function pageSegText(p: StaticPage): string {
  return p.segments.map((s) => STATIC_VERSIONS[s[0]].id + ' → ' + (s[1] === LAST ? '最新' : STATIC_VERSIONS[s[1]].id)).join('；');
}
function cssEsc(s: string): string {
  return s.replace(/["\\]/g, '\\$&');
}

function RelGroups({ groups }: { groups: RelSection['groups'] }) {
  return (
    <>
      {groups.map((g) => (
        <div key={g.name} className="vo-relgrp">
          <div className="vo-relgrp__h">
            <span className="vo-relgrp__name">{g.name}</span>
            <span className="vo-relgrp__n">{g.items.length}</span>
          </div>
          <ul className="vo-plainlist vo-plainlist--sub">
            {g.items.map((t, i) => <li key={i}>{t}</li>)}
          </ul>
        </div>
      ))}
    </>
  );
}

function ReleaseSectionTree({ sections, idPrefix }: { sections: RelSection[]; idPrefix: string }) {
  return (
    <div className="vo-relsecs">
      {sections.map((sec) => {
        const n = sectionCount(sec);
        const isFix = FIX_SECTIONS.includes(sec.name);
        const open = !isFix || n <= 5;
        return (
          <details key={`${idPrefix}:${sec.name}`} className="vo-relsec" open={open}>
            <summary className="vo-relsec__sum">
              <span className="vo-relsec__name">{sec.name}</span>
              <span className="vo-relsec__n">{n}</span>
              <span className="vo-chev">›</span>
            </summary>
            <div className="vo-relsec__body"><RelGroups groups={sec.groups} /></div>
          </details>
        );
      })}
    </div>
  );
}

function ReleaseMini({ sections }: { sections: RelSection[] }) {
  return (
    <>
      {sections.map((sec) => (
        <div key={sec.name} className="vo-relmini">
          <div className="vo-relmini__sec">{sec.name}</div>
          <RelGroups groups={sec.groups} />
        </div>
      ))}
    </>
  );
}

export default function VersionOverview() {
  const [searchParams] = useSearchParams();
  const [tab, setTab] = useState<TabKey>('versions');
  const [gq, setGq] = useState('');
  const [vIdx, setVIdx] = useState<number>(() => {
    const qv = searchParams.get('version');
    if (qv) {
      const k = normalizeVersionKey(qv);
      const i = STATIC_VERSIONS.findIndex((v) => normalizeVersionKey(v.id) === k);
      if (i >= 0) return i;
    }
    return LATEST_IDX;
  });
  const [cmpA, setCmpA] = useState(DEFAULT_A);
  const [cmpB, setCmpB] = useState(LATEST_IDX);
  const [pageQ, setPageQ] = useState('');
  const [pageStatus, setPageStatus] = useState('');
  const [pageFocus, setPageFocus] = useState<string | null>(null);
  const [ftQ, setFtQ] = useState('');
  const [ftPlat, setFtPlat] = useState('');
  const [ftFocus, setFtFocus] = useState<string | null>(null);

  const [featuresRaw, setFeaturesRaw] = useState<UspFeature[] | null>(null);
  const [summaries, setSummaries] = useState<Record<string, UspReleaseVersionSummary> | null>(null);
  const [loadError, setLoadError] = useState('');
  const [details, setDetails] = useState<Record<string, RelSection[]>>({});
  const detailsRef = useRef<Record<string, RelSection[]>>({});
  const summariesRef = useRef<Record<string, UspReleaseVersionSummary> | null>(null);
  const fetchingRef = useRef<Set<string>>(new Set());
  summariesRef.current = summaries;

  const load = useCallback(() => {
    setLoadError('');
    loadUspFeaturePreview()
      .then((res) => setFeaturesRaw(res.items))
      .catch((err) => {
        setFeaturesRaw((prev) => prev ?? []);
        setLoadError(err instanceof Error ? err.message : '加载功能表失败');
      });
    fetchUspReleaseVersions()
      .then((res) => {
        const map: Record<string, UspReleaseVersionSummary> = {};
        res.items.forEach((it) => { map[it.version_id] = it; });
        setSummaries(map);
      })
      .catch((err) => {
        setSummaries((prev) => prev ?? {});
        setLoadError((prev) => prev || (err instanceof Error ? err.message : '加载版本说明失败'));
      });
  }, []);

  useEffect(() => { load(); }, [load]);

  const ensureDetail = useCallback((key: string) => {
    if (!key || detailsRef.current[key] || fetchingRef.current.has(key)) return;
    if (!summariesRef.current || !summariesRef.current[key]) return;
    fetchingRef.current.add(key);
    fetchUspReleaseDetail(key)
      .then((detail) => {
        const secs = deriveReleaseSections(detail, STATIC_DATA.platformOrder);
        detailsRef.current = { ...detailsRef.current, [key]: secs };
        setDetails(detailsRef.current);
      })
      .catch(() => {
        detailsRef.current = { ...detailsRef.current, [key]: [] };
        setDetails(detailsRef.current);
      })
      .finally(() => fetchingRef.current.delete(key));
  }, []);

  // 当前版本说明
  useEffect(() => {
    ensureDetail(normalizeVersionKey(STATIC_VERSIONS[vIdx].id));
  }, [vIdx, summaries, ensureDetail]);

  // 对比区间内版本说明（区间过大时不逐个拉取）
  useEffect(() => {
    if (tab !== 'compare' || !summaries) return;
    const start = Math.min(cmpA, cmpB);
    const end = Math.max(cmpA, cmpB);
    const spanLen = end === start ? 1 : end - start;
    if (spanLen > MAX_COMPARE_DETAIL_VERSIONS) return;
    for (let i = start + (end === start ? 0 : 1); i <= end; i++) {
      ensureDetail(normalizeVersionKey(STATIC_VERSIONS[i].id));
    }
  }, [tab, cmpA, cmpB, summaries, ensureDetail]);

  const versions = useMemo<VersionItem[]>(() => STATIC_VERSIONS.map((sv, i) => {
    const key = normalizeVersionKey(sv.id);
    const release = summaries?.[key];
    const sections = details[key] ?? STATIC_DATA.earlySections[sv.id] ?? [];
    return { ...sv, index: i, key, release, sections };
  }), [summaries, details]);

  const idxByKey = useMemo(() => new Map(versions.map((v) => [v.key, v.index])), [versions]);

  const features = useMemo<OverviewFeature[]>(() => {
    if (!featuresRaw) return [];
    return featuresRaw.map((f) => ({
      id: f.feature_id,
      platform: f.platform,
      name: f.name,
      scope: (f.scope || '').split('。资料：')[0].trim(),
      evidence: f.implementation_evidence || '',
      firstIndex: resolveFirstIndex(f.first_release_version, idxByKey),
      pages: STATIC_DATA.featurePages[f.feature_id] || [],
    }));
  }, [featuresRaw, idxByKey]);

  const featsAt = useMemo(() => {
    const arr: OverviewFeature[][] = Array.from({ length: STATIC_VERSIONS.length }, () => []);
    features.forEach((f) => { if (f.firstIndex != null) arr[f.firstIndex].push(f); });
    return arr;
  }, [features]);

  const featuresByPage = useMemo(() => {
    const map = new Map<string, OverviewFeature[]>();
    features.forEach((f) => f.pages.forEach((r) => {
      const list = map.get(r);
      if (list) list.push(f);
      else map.set(r, [f]);
    }));
    return map;
  }, [features]);

  const platformStats = useMemo(() => {
    const map = new Map<string, { all: number; ver: number }>();
    features.forEach((f) => {
      const s = map.get(f.platform) || { all: 0, ver: 0 };
      s.all += 1;
      if (f.firstIndex != null) s.ver += 1;
      map.set(f.platform, s);
    });
    return map;
  }, [features]);

  const platformsSorted = useMemo(
    () => [...platformStats.keys()].sort((a, b) => (platformStats.get(b)?.all || 0) - (platformStats.get(a)?.all || 0) || a.localeCompare(b, 'zh-CN')),
    [platformStats],
  );

  const loading = featuresRaw === null || summaries === null;
  const searching = gq.trim().length > 0;

  // 跳转后滚动定位
  useEffect(() => {
    if (tab === 'pages' && pageFocus) {
      const el = document.querySelector(`[data-vo-page="${cssEsc(pageFocus)}"]`);
      if (el) requestAnimationFrame(() => el.scrollIntoView({ behavior: 'smooth', block: 'center' }));
    }
  }, [tab, pageFocus]);
  useEffect(() => {
    if (tab === 'features' && ftFocus) {
      const el = document.querySelector(`[data-vo-feature="${cssEsc(ftFocus)}"]`);
      if (el) requestAnimationFrame(() => el.scrollIntoView({ behavior: 'smooth', block: 'center' }));
    }
  }, [tab, ftFocus]);

  const selectTab = (next: TabKey) => {
    setTab(next);
    setGq('');
    setPageFocus(null);
    setFtFocus(null);
    window.scrollTo(0, 0);
  };
  const jumpPage = (route: string) => {
    setGq('');
    setPageQ('');
    setPageStatus('');
    setPageFocus(route);
    setTab('pages');
  };
  const jumpFeature = (id: string) => {
    const f = features.find((x) => x.id === id);
    setGq('');
    setFtQ('');
    setFtPlat(f?.platform || '');
    setFtFocus(id);
    setTab('features');
  };
  const goVersion = (idx: number) => {
    setVIdx(idx);
    setGq('');
    setTab('versions');
    window.scrollTo(0, 0);
  };

  const vCounts = (v: VersionItem): { add: number; fix: number } => {
    if (v.release) return { add: v.release.counts.requirement, fix: v.release.counts.bug };
    return releaseCounts(STATIC_DATA.earlySections[v.id] || []);
  };

  const pageChip = (p: StaticPage, del = false) => (
    <button key={p.route} type="button" className={`vo-chip ${del ? 'vo-chip--del' : 'vo-chip--add'}`} onClick={() => jumpPage(p.route)}>
      <span className="vo-chip__sym">{del ? '－' : '＋'}</span>{p.name}<code>{p.route}</code>
    </button>
  );
  const featChip = (f: OverviewFeature, cls = 'vo-chip--add', sym = '＋') => (
    <button key={f.id} type="button" className={`vo-chip ${cls}`} onClick={() => jumpFeature(f.id)}>
      {sym && <span className="vo-chip__sym">{sym}</span>}<code>{f.id}</code>{f.name}
    </button>
  );
  const pageChipPlain = (p: StaticPage) => (
    <button key={p.route} type="button" className="vo-chip vo-chip--blue" onClick={() => jumpPage(p.route)}>{p.name}<code>{p.route}</code></button>
  );
  const featChipPlain = (f: OverviewFeature) => (
    <button key={f.id} type="button" className="vo-chip vo-chip--blue" onClick={() => jumpFeature(f.id)}><code>{f.id}</code>{f.name}</button>
  );

  /* ---------------- 版本 ---------------- */
  const renderVersionPane = () => {
    const v = versions[vIdx];
    if (!v) return null;
    const addP = PAGES_ADD_AT[vIdx] || [];
    const delP = PAGES_DEL_AT[vIdx] || [];
    const addF = featsAt[vIdx] || [];
    const rc = vCounts(v);
    const tags: ReactNode[] = [];
    if (vIdx === LATEST_IDX) tags.push(<span key="latest" className="vo-tag vo-tag--blue">最新</span>);
    else if (v.planned && vIdx > LATEST_IDX) tags.push(<span key="plan" className="vo-tag vo-tag--amber">计划中</span>);
    if (v.early) tags.push(<span key="early" className="vo-tag">早期构建</span>);
    if (v.has_snapshot) {
      const tagTxt = v.tags.join(' / ') + (v.tag_alias ? `（按日期归入 ${v.id}）` : '');
      tags.push(<span key="snap" className="vo-tag">前端 tag {tagTxt}</span>);
    } else {
      const snap = effSnapIdx(vIdx);
      tags.push(<span key="nosnap" className="vo-tag vo-tag--dim">无前端快照{snap >= 0 ? ` · 沿用 ${STATIC_VERSIONS[snap].id}` : ''}</span>);
    }
    const sameSeries = STATIC_VERSIONS
      .map((sv, i) => ({ sv, i }))
      .filter(({ sv }) => seriesOf(sv) === seriesOf(v));
    const detailPending = !!v.release && details[v.key] === undefined;
    const relTotal = rc.add + rc.fix;

    return (
      <>
        <div className="vo-card vo-vpick">
          <label className="vo-field" htmlFor="vo-version-select">选择版本</label>
          <select id="vo-version-select" className="vo-select" aria-label="选择版本" value={vIdx} onChange={(e) => { setVIdx(Number(e.target.value)); setGq(''); }}>
            {versions.map((x, i) => (
              <option key={x.id} value={i}>{x.label}（{x.date}）{x.has_snapshot ? '' : ' · 无前端快照'}</option>
            ))}
          </select>
          {sameSeries.length > 1 && (
            <div className="vo-chipbar" aria-label="同系列版本">
              {sameSeries.map(({ sv, i }) => (
                <button key={sv.id} type="button" className={`vo-chipbtn${i === vIdx ? ' is-active' : ''}`} onClick={() => { setVIdx(i); setGq(''); }}>{sv.id}</button>
              ))}
            </div>
          )}
        </div>

        <article className="vo-card vo-vcard">
          <div className="vo-vtitle"><div className="vo-vtitle__ver">{v.label}</div><div className="vo-vtitle__date">{v.date}</div></div>
          <div className="vo-tags">{tags}</div>
          <div className="vo-stats">
            <div className="vo-stat"><b className="vo-stat__v">{rc.add}</b><span className="vo-stat__k">新增功能</span></div>
            <div className="vo-stat"><b className="vo-stat__v">{rc.fix}</b><span className="vo-stat__k">修复问题</span></div>
            <div className="vo-stat"><b className="vo-stat__v">＋{addP.length}<small> －{delP.length}</small></b><span className="vo-stat__k">页面变化</span></div>
            <div className="vo-stat"><b className="vo-stat__v">{addF.length}</b><span className="vo-stat__k">功能表新增</span></div>
          </div>

          <div className="vo-block">
            <h3 className="vo-block__t">前端页面变化<span className="vo-block__meta">{v.has_snapshot ? `＋${addP.length} －${delP.length}` : '无前端快照'}</span></h3>
            {!v.has_snapshot ? (
              <p className="vo-hint">本版本没有前端 git tag，页面状态{effSnapIdx(vIdx) >= 0 ? `沿用 ${STATIC_VERSIONS[effSnapIdx(vIdx)].id}` : '无数据'}。</p>
            ) : (!addP.length && !delP.length) ? (
              <p className="vo-hint">本版本前端页面无变化。</p>
            ) : (
              <div className="vo-chips">
                {addP.map((p) => <span key={`a:${p.route}`}>{pageChip(p)}</span>)}
                {delP.map((p) => <span key={`d:${p.route}`}>{pageChip(p, true)}</span>)}
              </div>
            )}
          </div>

          <div className="vo-block">
            <h3 className="vo-block__t">功能表首次收录<span className="vo-block__meta">{addF.length} 项</span></h3>
            {addF.length === 0 ? <p className="vo-hint">本版本没有首次收录的功能。</p> : (
              <div className="vo-chips">
                {addF.map((f) => <span key={f.id}>{featChip(f)}</span>)}
              </div>
            )}
          </div>

          <div className="vo-block">
            <h3 className="vo-block__t">版本说明<span className="vo-block__meta">按模块{relTotal ? ` · ${relTotal} 条` : ''}</span></h3>
            {detailPending ? <p className="vo-hint">版本说明加载中…</p>
              : v.sections.length > 0 ? <ReleaseSectionTree sections={v.sections} idPrefix={v.id} />
                : <p className="vo-hint">暂无版本说明记录。</p>}
          </div>

          <div className="vo-vnav">
            {vIdx > 0 ? (
              <button type="button" className="vo-vnav__btn" onClick={() => { setVIdx(vIdx - 1); setGq(''); }}>
                <span className="vo-vnav__dir">‹ 上一版本</span><span className="vo-vnav__id">{versions[vIdx - 1].label}</span>
              </button>
            ) : <span />}
            {vIdx < LAST ? (
              <button type="button" className="vo-vnav__btn vo-vnav__btn--next" onClick={() => { setVIdx(vIdx + 1); setGq(''); }}>
                <span className="vo-vnav__dir">下一版本 ›</span><span className="vo-vnav__id">{versions[vIdx + 1].label}</span>
              </button>
            ) : <span />}
          </div>
        </article>
      </>
    );
  };

  /* ---------------- 对比 ---------------- */
  const changeA = (i: number) => { if (i > cmpB) { setCmpA(cmpB); setCmpB(i); } else setCmpA(i); };
  const changeB = (i: number) => { if (i < cmpA) { setCmpB(cmpA); setCmpA(i); } else setCmpB(i); };

  const renderComparePane = () => {
    const single = cmpA === cmpB;
    const span = single ? [versions[cmpB]] : versions.slice(cmpA + 1, cmpB + 1);
    const pa = PAGES.filter((p) => presentAt(p, cmpA)).length;
    const pb = PAGES.filter((p) => presentAt(p, cmpB)).length;
    const newPages = single ? (PAGES_ADD_AT[cmpB] || []) : PAGES.filter((p) => !presentAt(p, cmpA) && presentAt(p, cmpB));
    const gonePages = single ? (PAGES_DEL_AT[cmpB] || []) : PAGES.filter((p) => presentAt(p, cmpA) && !presentAt(p, cmpB));
    const newFeats = single ? (featsAt[cmpB] || []) : features.filter((f) => f.firstIndex != null && f.firstIndex > cmpA && f.firstIndex <= cmpB);
    const added = span.reduce((s, v) => s + vCounts(v).add, 0);
    const fixed = span.reduce((s, v) => s + vCounts(v).fix, 0);
    const verCount = features.filter((f) => f.firstIndex != null).length;
    const notes: string[] = [];
    if (!single) {
      [cmpA, cmpB].forEach((x) => {
        if (!STATIC_VERSIONS[x].has_snapshot) {
          const snap = effSnapIdx(x);
          notes.push(`${STATIC_VERSIONS[x].id} 无前端 tag，页面轴${snap >= 0 ? `沿用 ${STATIC_VERSIONS[snap].id}` : '无数据'}`);
        }
      });
    }
    const lead = single
      ? `单版本视角：${versions[cmpB].label} 前端的 ${pb} 个页面中，本版本新增 ${newPages.length} 个、下线 ${gonePages.length} 个；功能表首次收录 ${newFeats.length} 项；发布说明新增 ${added} 条、修复 ${fixed} 个问题。`
      : `${versions[cmpA].label} → ${versions[cmpB].label}：前端页面 ${pa} → ${pb}（新增 ${newPages.length} · 下线 ${gonePages.length}）；功能表新增 ${newFeats.length} 项；${span.length} 个版本共新增功能 ${added} 条、修复 ${fixed} 个问题。`;

    const tiles = [
      { v: pb, k: '页面（B 时点）' },
      { v: newPages.length, k: single ? '本版本新页面' : '新增页面' },
      { v: gonePages.length, k: single ? '本版本下线页面' : '下线页面' },
      { v: newFeats.length, k: '功能表新增' },
      { v: added, k: '发布说明新增' },
      { v: fixed, k: '修复问题' },
    ];
    const spanNotes = span.filter((v) => vCounts(v).add > 0);
    const spanFixed = span.filter((v) => vCounts(v).fix > 0);
    const detailReady = span.length <= MAX_COMPARE_DETAIL_VERSIONS;

    const diffRowPage = (p: StaticPage, kind: 'add' | 'del') => (
      <button key={p.route} type="button" className="vo-drow" onClick={() => jumpPage(p.route)}>
        <span className={`vo-drow__sym vo-drow__sym--${kind}`}>{kind === 'del' ? '－' : '＋'}</span>
        <span className="vo-drow__body"><span className="vo-drow__name">{p.name}</span><code className="vo-drow__code">{p.route}</code></span>
        <span className="vo-drow__meta">{p.removed ? `${p.first} ～ ${p.last}` : `${p.first} 起`}</span>
      </button>
    );
    const diffRowFeat = (f: OverviewFeature) => (
      <button key={f.id} type="button" className="vo-drow" onClick={() => jumpFeature(f.id)}>
        <span className="vo-drow__sym vo-drow__sym--feat">＋</span>
        <span className="vo-drow__body"><span className="vo-drow__name">{f.name}</span><code className="vo-drow__code">{f.id} · {f.platform}</code></span>
        <span className="vo-drow__meta">{f.firstIndex != null ? versions[f.firstIndex].id : '待定'}</span>
      </button>
    );
    const diffSec = (title: string, dotClass: string, rows: ReactNode[], emptyText: string) => (
      <div className="vo-diffsec">
        <h3 className="vo-diffsec__t"><i className={`vo-dot ${dotClass}`} />{title}<span className="vo-cnt">（{rows.length}）</span></h3>
        {rows.length ? rows : <p className="vo-hint">{emptyText}</p>}
      </div>
    );

    return (
      <>
        <div className="vo-card vo-cmp-pick">
          <div className="vo-cmp-field vo-cmp-field--a">
            <label className="vo-field" htmlFor="vo-cmp-a">基准版本 A（旧）</label>
            <select id="vo-cmp-a" className="vo-select" aria-label="基准版本 A" value={cmpA} onChange={(e) => changeA(Number(e.target.value))}>
              {versions.map((x, i) => <option key={x.id} value={i}>{x.label}（{x.date}）{x.has_snapshot ? '' : ' · 无前端快照'}</option>)}
            </select>
          </div>
          <button type="button" className="vo-swapbtn" onClick={() => { setCmpA(cmpB); setCmpB(cmpA); }}>⇅ 交换 A / B</button>
          <div className="vo-cmp-field vo-cmp-field--b">
            <label className="vo-field" htmlFor="vo-cmp-b">对比版本 B（新）</label>
            <select id="vo-cmp-b" className="vo-select" aria-label="对比版本 B" value={cmpB} onChange={(e) => changeB(Number(e.target.value))}>
              {versions.map((x, i) => <option key={x.id} value={i}>{x.label}（{x.date}）{x.has_snapshot ? '' : ' · 无前端快照'}</option>)}
            </select>
          </div>
          <div className="vo-cmp-presets">
            {PRESETS.map((p) => {
              const active = staticIdx(p.a) === cmpA && staticIdx(p.b) === cmpB;
              return <button key={p.key} type="button" className={`vo-chipbtn${active ? ' is-active' : ''}`} onClick={() => { setCmpA(staticIdx(p.a)); setCmpB(staticIdx(p.b)); }}>{p.label}</button>;
            })}
          </div>
        </div>

        <div className="vo-card">
          <div className="vo-cmp-head">
            <b>{single ? versions[cmpB].label : `${versions[cmpA].label} → ${versions[cmpB].label}`}</b>
            <span>{single ? versions[cmpB].date : `${versions[cmpA].date} → ${versions[cmpB].date} · 区间 ${span.length} 个版本`}</span>
          </div>
          <div className="vo-stats vo-stats--3">
            {tiles.map((t) => <div key={t.k} className="vo-stat"><b className="vo-stat__v">{t.v}</b><span className="vo-stat__k">{t.k}</span></div>)}
          </div>
          <p className="vo-lead" style={{ marginTop: 12 }}>{lead}</p>
          {notes.map((n) => <p key={n} className="vo-hint" style={{ marginTop: 6 }}>注：{n}。</p>)}
          <p className="vo-hint" style={{ marginTop: 6 }}>功能表 {features.length} 项中 {verCount} 项有首次版本，“功能表新增”只统计这些项；其余 {features.length - verCount} 项版本待定。</p>
        </div>

        <div className="vo-card">
          <div className="vo-diffgrid">
            {diffSec(single ? '本版本新增页面' : '前端页面 · 新增', 'vo-dot--add', newPages.map((p) => diffRowPage(p, 'add')), '无新增页面')}
            {diffSec(single ? '本版本下线页面' : '前端页面 · 下线', 'vo-dot--del', gonePages.map((p) => diffRowPage(p, 'del')), '无下线页面')}
            {diffSec(single ? '本版本首次收录功能' : '功能表 · 新增', 'vo-dot--blue', newFeats.map((f) => diffRowFeat(f)), '无新增功能')}
          </div>

          {spanNotes.length > 0 && (
            <details className="vo-acc vo-acc--card">
              <summary className="vo-acc__summary">
                <span className="vo-acc__t">发布说明 · 新增与优化</span>
                <span className="vo-acc__n">{added}</span>
                <span className="vo-acc__s">条 · {spanNotes.length} 个版本 · 按模块</span>
                <span className="vo-chev">›</span>
              </summary>
              <div className="vo-acc__body vo-accbody">
                {!detailReady ? <p className="vo-hint">区间版本较多（{span.length} 个），请在「版本」页逐版本查看版本说明。</p> : spanNotes.map((v) => (
                  <div key={v.id} className="vo-vgroup">
                    <div className="vo-vgroup__h"><b>{v.id}</b><span>{v.date} · {vCounts(v).add} 条</span></div>
                    {details[v.key] !== undefined
                      ? <ReleaseMini sections={v.sections.filter((s) => !FIX_SECTIONS.includes(s.name))} />
                      : <p className="vo-hint">版本说明加载中…</p>}
                  </div>
                ))}
              </div>
            </details>
          )}
          {spanFixed.length > 0 && (
            <details className="vo-acc vo-acc--card">
              <summary className="vo-acc__summary">
                <span className="vo-acc__t">发布说明 · 问题修复</span>
                <span className="vo-acc__n">{fixed}</span>
                <span className="vo-acc__s">个 · {spanFixed.length} 个版本 · 按模块</span>
                <span className="vo-chev">›</span>
              </summary>
              <div className="vo-acc__body vo-accbody">
                {!detailReady ? <p className="vo-hint">区间版本较多（{span.length} 个），请在「版本」页逐版本查看版本说明。</p> : spanFixed.map((v) => (
                  <div key={v.id} className="vo-vgroup">
                    <div className="vo-vgroup__h"><b>{v.id}</b><span>{v.date} · 修复 {vCounts(v).fix} 个</span></div>
                    {details[v.key] !== undefined
                      ? <ReleaseMini sections={v.sections.filter((s) => FIX_SECTIONS.includes(s.name))} />
                      : <p className="vo-hint">版本说明加载中…</p>}
                  </div>
                ))}
              </div>
            </details>
          )}
        </div>
      </>
    );
  };

  /* ---------------- 页面 / 功能 行 ---------------- */
  const renderPageDetails = (p: StaticPage, withPill: boolean) => {
    const feats = featuresByPage.get(p.route) || [];
    const fi = p.segments[0][0];
    return (
      <details className="vo-pitem" data-vo-page={p.route} open={pageFocus === p.route} key={p.route}>
        <summary className="vo-pitem__sum">
          <div className="vo-pitem__main">
            <div className="vo-pitem__name">{p.name}{p.removed && <span className="vo-tag vo-tag--red">已下线</span>}{feats.length > 0 && <span className="vo-tag vo-tag--dim">功能 {feats.length}</span>}</div>
            <code className="vo-pitem__route">{p.route}</code>
          </div>
          {withPill && <span className="vo-pill vo-pill--blue">{versions[fi].id} 起</span>}
          <span className="vo-chev">›</span>
        </summary>
        <div className="vo-pitem__body">
          <div className="vo-kv"><span className="vo-kv__k">存在版本</span><span>{pageSegText(p)}{p.removed ? '（已下线）' : ''}</span></div>
          <div className="vo-kv"><span className="vo-kv__k">所属菜单</span><span>{p.group}</span></div>
          {feats.length > 0 && (
            <div className="vo-kv vo-kv--top"><span className="vo-kv__k">关联功能</span><div className="vo-chips">{feats.map((f) => featChipPlain(f))}</div></div>
          )}
          <button type="button" className="vo-govbtn" onClick={() => goVersion(fi)}>在「版本」页查看 {versions[fi].id} ›</button>
        </div>
      </details>
    );
  };

  const renderFeatureDetails = (f: OverviewFeature, showPlatform: boolean, withGoVersion: boolean) => {
    const fi = f.firstIndex ?? -1;
    const known = fi >= 0;
    return (
      <details className="vo-fitem" data-vo-feature={f.id} open={ftFocus === f.id} key={f.id}>
        <summary className="vo-fitem__sum">
          <div className="vo-fitem__main">
            <div className="vo-fitem__name">{f.name}</div>
            <div className="vo-fitem__sub"><code>{f.id}</code>{showPlatform ? ` · ${f.platform}` : ''}{f.pages.length ? ` · 关联页面 ${f.pages.length} 个` : ''}</div>
          </div>
          <span className={`vo-pill ${known ? 'vo-pill--blue' : 'vo-pill--todo'}`}>{known ? `${versions[fi].id} 起` : '待定'}</span>
          <span className="vo-chev">›</span>
        </summary>
        <div className="vo-fitem__body">
          {f.scope && f.scope !== f.name && <p className="vo-fscope">{f.scope}</p>}
          <div className="vo-kv"><span className="vo-kv__k">首次版本</span><span>{known ? `${versions[fi].label}（${versions[fi].date}）` : '版本待定'}</span></div>
          {f.pages.length > 0 && (
            <div className="vo-kv vo-kv--top"><span className="vo-kv__k">关联页面</span><div className="vo-chips">
              {f.pages.map((r) => { const p = PAGES.find((x) => x.route === r); return p ? pageChipPlain(p) : <code key={r}>{r}</code>; })}
            </div></div>
          )}
          <div className="vo-kv vo-kv--top"><span className="vo-kv__k">实现依据</span><span className="vo-ev">{f.evidence || '—'}</span></div>
          {withGoVersion && known && <button type="button" className="vo-govbtn" onClick={() => goVersion(fi)}>在「版本」页查看 {versions[fi].id} ›</button>}
        </div>
      </details>
    );
  };

  /* ---------------- 页面 ---------------- */
  const renderPagesPane = () => {
    const ql = pageQ.trim().toLowerCase();
    const nActive = PAGES.filter((p) => !p.removed).length;
    const list = PAGES.filter((p) => {
      if (pageStatus === 'active' && p.removed) return false;
      if (pageStatus === 'removed' && !p.removed) return false;
      if (ql && !(p.name.toLowerCase().includes(ql) || p.route.toLowerCase().includes(ql) || p.group.toLowerCase().includes(ql))) return false;
      return true;
    });
    const forceOpen = !!(ql || pageStatus);
    const focusGroup = pageFocus ? PAGES.find((p) => p.route === pageFocus)?.segments[0][0] : undefined;
    const groups = new Map<number, StaticPage[]>();
    list.forEach((p) => {
      const vi = p.segments[0][0];
      const arr = groups.get(vi);
      if (arr) arr.push(p);
      else groups.set(vi, [p]);
    });
    const order = [...groups.keys()].sort((a, b) => b - a);
    return (
      <>
        <div className="vo-card vo-filters">
          <input type="search" className="vo-search" placeholder="搜索页面名或路由…" aria-label="搜索页面" value={pageQ} onChange={(e) => { setPageQ(e.target.value); setPageFocus(null); }} />
          <div className="vo-segbar" role="group" aria-label="按状态筛选">
            {[
              { key: '', label: '全部', n: PAGES.length },
              { key: 'active', label: '现行', n: nActive },
              { key: 'removed', label: '已下线', n: PAGES.length - nActive },
            ].map((it) => (
              <button key={it.key} type="button" className={`vo-segchip${pageStatus === it.key ? ' is-active' : ''}`} onClick={() => { setPageStatus(it.key); setPageFocus(null); }}>
                {it.label}<small>{it.n}</small>
              </button>
            ))}
          </div>
        </div>
        <div className="vo-listmeta">
          <span>{ql || pageStatus ? `筛选出 ${list.length} / ${PAGES.length} 个页面` : `共 ${PAGES.length} 个页面，按首次出现版本分组`}</span>
          <span>点版本展开 · 点页面看详情</span>
        </div>
        {list.length === 0 ? <div className="vo-card vo-empty">没有匹配的页面</div> : (
          <div className="vo-grouplist">
            {order.map((vi) => {
              const rows = (groups.get(vi) || []).slice().sort((x, y) => x.name.localeCompare(y.name, 'zh-CN') || x.route.localeCompare(y.route));
              return (
                <details key={vi} className="vo-vgroup" open={forceOpen || focusGroup === vi}>
                  <summary className="vo-vgroup__h">
                    <span className="vo-vgroup__ver">{versions[vi].id}</span>
                    <span className="vo-vgroup__date">{versions[vi].date}</span>
                    <span className="vo-vgroup__count">{rows.length} 个页面</span>
                    <span className="vo-vgroup__chev">›</span>
                  </summary>
                  <div className="vo-vgroup__body">{rows.map((p) => renderPageDetails(p, false))}</div>
                </details>
              );
            })}
          </div>
        )}
      </>
    );
  };

  /* ---------------- 功能 ---------------- */
  const renderFeaturesPane = () => {
    const ql = ftQ.trim().toLowerCase();
    const plat = ftPlat;
    const dirMode = !ql && !plat;
    const chipNodes: ReactNode[] = [
      <button key="__all" type="button" className={`vo-chipbtn${plat === '' ? ' is-active' : ''}`} onClick={() => { setFtPlat(''); setFtFocus(null); }}>全部<small>{features.length}</small></button>,
      ...platformsSorted.map((p) => (
        <button key={p} type="button" className={`vo-chipbtn${plat === p ? ' is-active' : ''}`} onClick={() => { setFtPlat(p); setFtFocus(null); }}>{p}<small>{platformStats.get(p)?.all || 0}</small></button>
      )),
    ];
    if (dirMode) {
      return (
        <>
          <div className="vo-card vo-filters">
            <input type="search" className="vo-search" placeholder="搜索功能名、编号或说明…" aria-label="搜索功能" value={ftQ} onChange={(e) => { setFtQ(e.target.value); setFtFocus(null); }} />
            <div className="vo-chipbar" aria-label="按平台筛选">{chipNodes}</div>
          </div>
          <div className="vo-card vo-card--flush vo-platgrid">
            {platformsSorted.map((p) => {
              const st = platformStats.get(p) || { all: 0, ver: 0 };
              const pending = st.all - st.ver;
              return (
                <button key={p} type="button" className="vo-platrow" onClick={() => { setFtPlat(p); setFtFocus(null); window.scrollTo(0, 0); }}>
                  <span className="vo-platrow__main">
                    <span className="vo-platrow__name">{p}</span>
                    <span className="vo-platrow__meta">{st.all} 项 · {pending ? `版本待定 ${pending} 项` : '全部有版本'}</span>
                  </span>
                  <span className="vo-chev">›</span>
                </button>
              );
            })}
          </div>
        </>
      );
    }
    const rows = features.filter((f) => {
      if (plat && f.platform !== plat) return false;
      if (ql && !(f.name + ' ' + f.id + ' ' + f.scope + ' ' + f.evidence + ' ' + f.platform).toLowerCase().includes(ql)) return false;
      return true;
    }).slice().sort((x, y) => {
      const fx = x.firstIndex == null ? -1 : x.firstIndex;
      const fy = y.firstIndex == null ? -1 : y.firstIndex;
      if (fx !== fy) return fy - fx;
      return x.id.localeCompare(y.id);
    });
    return (
      <>
        <div className="vo-card vo-filters">
          <input type="search" className="vo-search" placeholder="搜索功能名、编号或说明…" aria-label="搜索功能" value={ftQ} onChange={(e) => { setFtQ(e.target.value); setFtFocus(null); }} />
          <div className="vo-chipbar" aria-label="按平台筛选">{chipNodes}</div>
        </div>
        <div className="vo-ftlist-head">
          <b>{plat || '搜索结果'}</b>
          <span>{rows.length} 项{plat ? ' · 点功能看详情' : ''}</span>
          {plat && <button type="button" className="vo-linkbtn" onClick={() => { setFtPlat(''); setFtQ(''); setFtFocus(null); }}>‹ 全部平台</button>}
        </div>
        {rows.length === 0 ? <div className="vo-card vo-empty">没有匹配的功能</div> : (
          <div className="vo-card vo-card--flush vo-featgrid">
            {rows.map((f) => renderFeatureDetails(f, !plat, true))}
          </div>
        )}
      </>
    );
  };

  /* ---------------- 全局搜索 ---------------- */
  const renderSearchResults = () => {
    const ql = gq.trim().toLowerCase();
    const fRank = (f: OverviewFeature) => { const nm = f.name.toLowerCase(); if (nm === ql) return 0; if (nm.includes(ql)) return 1; if (f.id.toLowerCase().includes(ql)) return 2; return 3; };
    const feats = features.filter((f) => (f.name + ' ' + f.id + ' ' + f.scope + ' ' + f.evidence + ' ' + f.platform).toLowerCase().includes(ql))
      .sort((x, y) => {
        const rx = fRank(x), ry = fRank(y);
        if (rx !== ry) return rx - ry;
        const fx = x.firstIndex == null ? -1 : x.firstIndex;
        const fy = y.firstIndex == null ? -1 : y.firstIndex;
        if (fx !== fy) return fy - fx;
        return x.id.localeCompare(y.id);
      });
    const pRank = (p: StaticPage) => { const nm = p.name.toLowerCase(), rt = p.route.toLowerCase(); if (nm === ql || rt === ql) return 0; if (nm.includes(ql) || rt.includes(ql)) return 1; return 2; };
    const pages = PAGES.filter((p) => (p.name + ' ' + p.route + ' ' + p.group).toLowerCase().includes(ql))
      .sort((x, y) => {
        const rx = pRank(x), ry = pRank(y);
        if (rx !== ry) return rx - ry;
        return y.segments[0][0] - x.segments[0][0];
      });
    return (
      <section className="vo-searchpane" aria-label="搜索结果">
        <div className="vo-sr-head"><b>“{gq.trim()}” 的搜索结果</b><span>功能 {feats.length} · 页面 {pages.length}</span></div>
        {feats.length === 0 && pages.length === 0 ? (
          <div className="vo-card vo-empty">没有匹配的功能或页面，换个词试试（功能名、编号、页面名、路由都可以）。</div>
        ) : (
          <>
            {feats.length > 0 && (
              <>
                <div className="vo-ftlist-head"><b>功能</b><span>{feats.length} 项</span></div>
                <div className="vo-card vo-card--flush">{feats.map((f) => renderFeatureDetails(f, true, true))}</div>
              </>
            )}
            {pages.length > 0 && (
              <>
                <div className="vo-ftlist-head" style={{ marginTop: 14 }}><b>页面</b><span>{pages.length} 个</span></div>
                <div className="vo-card vo-card--flush">{pages.map((p) => renderPageDetails(p, true))}</div>
              </>
            )}
          </>
        )}
      </section>
    );
  };

  return (
    <div className="version-overview">
      <header className="vo-topbar">
        <div className="vo-topbar__in">
          <div className="vo-topbar__row">
            <Link to="/admin" className="vo-topbar__back" aria-label="返回后台管理"><ArrowLeft size={20} aria-hidden="true" /></Link>
            <h1>版本全景</h1>
          </div>
          <div className="vo-gqwrap">
            <input
              type="search"
              className="vo-search vo-gq"
              placeholder="搜功能 / 页面：名称、编号或路由…"
              aria-label="搜索功能或页面"
              autoComplete="off"
              value={gq}
              onChange={(e) => setGq(e.target.value)}
            />
            {gq.length > 0 && <button type="button" className="vo-gq-cancel" onClick={() => setGq('')}>取消</button>}
          </div>
          <nav className="vo-tabs" role="tablist" aria-label="视图切换">
            {TABS.map((t) => (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={tab === t.key}
                className={`vo-tab${tab === t.key ? ' is-active' : ''}`}
                onClick={() => selectTab(t.key)}
              >{t.label}</button>
            ))}
          </nav>
        </div>
      </header>
      <main className="vo-main" data-view={searching ? 'search' : loading ? 'loading' : tab}>
        {loadError && <div className="vo-card vo-error" role="alert">{loadError}</div>}
        {loading && <div className="vo-card vo-hint">正在加载版本与功能数据…</div>}
        {!loading && (
          searching ? renderSearchResults()
            : tab === 'versions' ? renderVersionPane()
              : tab === 'compare' ? renderComparePane()
                : tab === 'pages' ? renderPagesPane()
                  : renderFeaturesPane()
        )}
      </main>
      <footer className="vo-foot">
        <details>
          <summary>数据口径说明（点开）</summary>
          <p>版本与发布说明：测试/生产 Release 工作台（usp_release_documents，按「新增功能 / 功能优化 / 功能变更 / 问题修复」→ 子平台模块分组；早期构建沿用历史发布说明）。前端页面：ep-rcs-front 全部 69 个 git tag 的 src/router/index.js 有效路由（剔除测试路由与 /login，去掉被注释的路由）。页面名与菜单分组：ui_pages.md。功能表：usp_features。最早前端 tag「V1.1.1」（2025-06-10）按日期归入 v1.0.1，与 7 月的 v1.1.1 不是同一版本。</p>
        </details>
      </footer>
    </div>
  );
}
