import { useCallback, useId, useMemo, useState } from 'react';
import { ExternalLink, Minus, Plus, RotateCcw } from 'lucide-react';
import type { UspGraph, UspGraphEdge } from '@/api/usp';
import { useProductApi } from './productApi';
import { UspCard, UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';

type Box = { x: number; y: number; w: number; h: number };

function anchor(box: Box, side: string, offset = 0.5): [number, number] {
  const position = Math.max(0.08, Math.min(0.92, offset));
  if (side === 'left') return [box.x, box.y + box.h * position];
  if (side === 'top') return [box.x + box.w * position, box.y];
  if (side === 'bottom') return [box.x + box.w * position, box.y + box.h];
  return [box.x + box.w, box.y + box.h * position];
}

function edgePath(edge: UspGraphEdge, boxes: Map<string, Box>): string | null {
  const source = boxes.get(edge.from);
  const target = boxes.get(edge.to);
  if (!source || !target) return null;
  const deltaX = target.x + target.w / 2 - source.x - source.w / 2;
  const deltaY = target.y + target.h / 2 - source.y - source.h / 2;
  const horizontal = Math.abs(deltaX) * 1.15 >= Math.abs(deltaY);
  const fromSide = edge.from_side || (horizontal ? (deltaX >= 0 ? 'right' : 'left') : (deltaY >= 0 ? 'bottom' : 'top'));
  const toSide = edge.to_side || (horizontal ? (deltaX >= 0 ? 'left' : 'right') : (deltaY >= 0 ? 'top' : 'bottom'));
  const start = anchor(source, fromSide, edge.from_t);
  const end = anchor(target, toSide, edge.to_t);
  const bend = Math.max(30, Math.hypot(end[0] - start[0], end[1] - start[1]) * 0.35);
  const control = (point: [number, number], side: string) => [
    point[0] + (side === 'right' ? bend : side === 'left' ? -bend : 0),
    point[1] + (side === 'bottom' ? bend : side === 'top' ? -bend : 0),
  ];
  const first = control(start, fromSide);
  const second = control(end, toSide);
  return `M ${start.join(' ')} C ${first.join(' ')}, ${second.join(' ')}, ${end.join(' ')}`;
}

function GraphCanvas({ graph, zoom, onNested }: { graph: UspGraph; zoom: number; onNested: (board: string) => void }) {
  const markerId = useId().replace(/:/g, '');
  const { boxes, bounds } = useMemo(() => {
    const boxes = new Map<string, Box>();
    graph.groups.forEach((group) => boxes.set(group.id, group));
    graph.nodes.forEach((node) => boxes.set(node.id, { ...node, w: node.w || graph.node_w || 160, h: node.h || graph.node_h || 52 }));
    const all = [...boxes.values()];
    const left = Math.min(0, ...all.map((box) => box.x - 28));
    const top = Math.min(0, ...all.map((box) => box.y - 28));
    return { boxes, bounds: { left, top, width: Math.max(320, ...all.map((box) => box.x + box.w + 28)) - left, height: Math.max(180, ...all.map((box) => box.y + box.h + 28)) - top } };
  }, [graph]);

  return (
    <div className="usp-topology-scroll" role="region" aria-label="USP 功能拓扑画布" tabIndex={0}>
      <svg role="img" aria-label="USP 功能拓扑图" viewBox={`${bounds.left} ${bounds.top} ${bounds.width} ${bounds.height}`} width={bounds.width} height={bounds.height} style={{ width: `${zoom * 100}%`, height: 'auto' }}>
        <defs><marker id={markerId} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#90a4b0" /></marker></defs>
        {graph.groups.map((group) => (
          <g key={group.id}>
            <rect x={group.x} y={group.y} width={group.w} height={group.h} rx="8" fill="#f8fbfd" stroke="#acbdca" strokeDasharray="5 4" />
            <text x={group.x + 10} y={group.y + 18} fill="#4083ac" fontSize="12">{group.title || group.id}</text>
          </g>
        ))}
        {graph.edges.map((edge, index) => {
          const path = edgePath(edge, boxes);
          return path ? <path key={`${edge.from}-${edge.to}-${index}`} d={path} fill="none" stroke="#90a4b0" strokeWidth="1.4" markerEnd={`url(#${markerId})`} /> : null;
        })}
        {graph.nodes.map((node) => {
          const box = boxes.get(node.id)!;
          return (
            <g key={node.id} className={`usp-topology-node${node.nested_board ? ' is-nested' : ''}`}>
              <rect x={box.x} y={box.y} width={box.w} height={box.h} rx="5" fill={node.band === 'done' ? '#e7f3ed' : '#eaf5fc'} stroke={node.band === 'done' ? '#72ab8a' : '#74b9e5'} strokeWidth="1.5" />
              <foreignObject x={box.x + 7} y={box.y + 4} width={Math.max(1, box.w - 14)} height={Math.max(1, box.h - 8)}>
                <div className="usp-topology-label"><span>{node.title}</span>{node.version && <small>{node.version}</small>}</div>
              </foreignObject>
              {node.nested_board && <a href="#" aria-label={`展开${node.title}子拓扑`} onClick={(event) => { event.preventDefault(); onNested(node.nested_board!); }}><rect x={box.x} y={box.y} width={box.w} height={box.h} fill="transparent" rx="5" /><title>展开子拓扑</title></a>}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

export default function UspTopology() {
  const { product, api: { fetchUspGraph, uspPortalUrl } } = useProductApi();
  const [board, setBoard] = useState('');
  const [zoom, setZoom] = useState(1);
  const load = useCallback(() => fetchUspGraph(board || undefined), [board, fetchUspGraph]);
  const resource = useUspResource(load);
  const graph = resource.data;
  const domains = graph?.domains || [];
  const changeBoard = (next: string) => { setBoard(next); setZoom(1); };
  const changeZoom = (step: number) => setZoom((current) => Math.max(0.5, Math.min(3, Math.round((current + step) * 10) / 10)));

  return (
    <UspCard title="功能拓扑图" action={
      <div className="usp-zoom-controls">
        <button className="usp-icon-button" type="button" aria-label="缩小拓扑" disabled={zoom <= 0.5} onClick={() => changeZoom(-0.1)}><Minus size={16} /></button>
        <span className="usp-zoom-value" aria-live="polite">{Math.round(zoom * 100)}%</span>
        <button className="usp-icon-button" type="button" aria-label="放大拓扑" disabled={zoom >= 3} onClick={() => changeZoom(0.1)}><Plus size={16} /></button>
        <button className="usp-icon-button" type="button" aria-label="复位拓扑" onClick={() => setZoom(1)}><RotateCcw size={16} /></button>
      </div>
    }>
      <div className="usp-topology-toolbar">
        {domains.length > 0 && <select aria-label="功能领域" value={graph?.board || board} onChange={(event) => changeBoard(event.target.value)}>
          {!domains.some((domain) => domain.rel_path === graph?.board) && <option value={graph?.board || board}>子拓扑</option>}
          {domains.map((domain) => <option key={domain.id} value={domain.rel_path}>{domain.title}</option>)}
        </select>}
        {board && <button className="usp-button" type="button" onClick={() => changeBoard('')}>返回根图</button>}
        <a className="usp-text-link" href={uspPortalUrl(product)} target="_blank" rel="noopener noreferrer">在功能拓扑打开<ExternalLink size={13} /></a>
      </div>
      <UspResourceState {...resource} label="功能拓扑" />
      {graph && (graph.nodes.length || graph.groups.length ? <GraphCanvas graph={graph} zoom={zoom} onNested={changeBoard} /> : <p className="usp-empty">暂无功能拓扑数据</p>)}
      <p className="usp-hint">实时读取 USP 功能拓扑，可缩放查看；功能描述暂不展示。</p>
    </UspCard>
  );
}
