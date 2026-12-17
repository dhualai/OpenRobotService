import { useCallback, useState } from 'react';
import { ExternalLink, FileText, Link2, Plus, Upload } from 'lucide-react';
import { downloadProductDocumentSource, fetchProductDocuments, fetchTopologyDocuments, topologyDocumentUrl, type DocumentKind, type DocumentSource, type ProductDocument, type TopologyDocumentOption } from '@/api/productDocuments';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';
import { useProductApi } from './productApi';
import { useUspResource } from './uspResource';
import { UspResourceState } from './UspCard';
import ProductDocumentEditor from './ProductDocumentEditor';
import ProductTopologyDocumentPicker from './ProductTopologyDocumentPicker';

const groups: { kind: DocumentKind; title: string }[] = [{ kind: 'technical', title: '技术方案文档' }, { kind: 'test', title: '测试文档' }];

export default function ProductManagedDocuments({ versionId, onEdit }: { versionId: string; onEdit?: () => void }) {
  const { product } = useProductApi();
  const load = useCallback(() => fetchProductDocuments(product, versionId), [product, versionId]);
  const resource = useUspResource(load);
  const [editor, setEditor] = useState<{ kind: DocumentKind; document?: ProductDocument; uploadFirst?: boolean } | null>(null);
  const [downloadError, setDownloadError] = useState('');
  const [downloading, setDownloading] = useState<string | null>(null);
  const [picking, setPicking] = useState<DocumentKind | null>(null);
  const needsCatalogue = picking !== null || Object.values(resource.data?.topology_links || {}).some((items) => items.length > 0);
  const loadCatalogue = useCallback(() => needsCatalogue ? fetchTopologyDocuments(product) : Promise.resolve<TopologyDocumentOption[]>([]), [product, needsCatalogue]);
  const catalogue = useUspResource(loadCatalogue);

  const open = (kind: DocumentKind, document?: ProductDocument, uploadFirst = false) => {
    onEdit?.();
    setEditor({ kind, document, uploadFirst });
  };
  const download = async (source: DocumentSource) => {
    setDownloading(source.id);
    setDownloadError('');
    try { await downloadProductDocumentSource(product, versionId, source); }
    catch (failure) { setDownloadError(failure instanceof Error ? failure.message : '下载失败，请重试'); }
    finally { setDownloading(null); }
  };

  return <div className="usp-managed-documents">
    <UspResourceState {...resource} label="技术方案与测试文档" />
    {needsCatalogue && !picking && <UspResourceState {...catalogue} label="拓扑文档目录" />}
    {groups.map(({ kind, title }) => {
      const items = resource.data?.items.filter((item) => item.kind === kind) || [];
      const links = resource.data?.topology_links?.[kind] || [];
      return <section className="usp-doc-group" aria-label={title} key={kind}>
        <div className="usp-managed-documents__heading"><h3>{title}</h3>
          {resource.data?.can_edit && <div className="usp-managed-documents__actions">
            <button className="usp-button" type="button" aria-label={`从拓扑平台选择${title}`} onClick={() => { onEdit?.(); setPicking(kind); }}><Link2 size={13} />从拓扑平台选择</button>
            <button className="usp-button" type="button" aria-label={`上传${title}`} onClick={() => open(kind, undefined, true)}><Upload size={13} />上传</button>
            <button className="usp-button" type="button" aria-label={`新建${title}`} onClick={() => open(kind)}><Plus size={13} />新建</button>
          </div>}
        </div>
        {!items.length && !links.length && !resource.loading && !resource.error && <p className="usp-empty usp-empty--compact">暂无{title}</p>}
        {links.length > 0 && <ul className="usp-doc-list">{links.map((reference) => {
          const option = catalogue.data?.find((item) => item.type === reference.type && item.id === reference.id);
          return <li key={`${reference.type}:${reference.id}`}>{option ? <a href={topologyDocumentUrl(product, reference)} target="_blank" rel="noopener noreferrer"><FileText size={15} /><span>{option.title}</span><ExternalLink size={12} /></a> : <span className="usp-hint">{catalogue.loading ? '正在读取拓扑文档' : catalogue.error ? '无法读取拓扑文档' : '文档已删除或不可访问'}（{reference.type}:{reference.id}）</span>}</li>;
        })}</ul>}
        <ul className="usp-managed-documents__list">{items.map((item) => <li key={item.id}>
          <details><summary><FileText size={15} /><span>{item.title}</span></summary><div className="usp-managed-documents__preview"><MarkdownRenderer content={item.content || '暂无正文'} compact /></div></details>
          <div className="usp-managed-documents__meta"><span>最后修改：{item.updated_by_name} · {new Date(item.updated_at).toLocaleString('zh-CN', { hour12: false })}</span>
            <div className="usp-managed-documents__actions">
              {item.source && <button className="usp-button" type="button" disabled={downloading !== null} aria-label={`下载原件 ${item.source.filename}`} onClick={() => { void download(item.source!); }}>{downloading === item.source.id ? '下载中…' : '下载原件'}</button>}
              {resource.data?.can_edit && <button className="usp-button" type="button" aria-label={`编辑文档 ${item.title}`} onClick={() => open(kind, item)}>编辑</button>}
            </div>
          </div>
        </li>)}</ul>
      </section>;
    })}
    {downloadError && <p className="usp-error" role="alert">{downloadError}</p>}
    {picking && resource.data && <ProductTopologyDocumentPicker key={`${product}:${versionId}:${picking}`} product={product} versionId={versionId} kind={picking} items={resource.data.topology_links?.[picking] || []} revision={resource.data.topology_revisions?.[picking]} catalogue={catalogue} onClose={() => setPicking(null)} onSaved={(saved) => {
      const kind = picking;
      resource.setState((previous) => previous.data ? { ...previous, data: {
        ...previous.data,
        topology_links: { technical: [], test: [], ...previous.data.topology_links, [kind]: saved.items },
        topology_revisions: { technical: '', test: '', ...previous.data.topology_revisions, [kind]: saved.revision },
      } } : previous);
      setPicking(null);
    }} />}
    {editor && <ProductDocumentEditor key={`${product}:${versionId}:${editor.document?.id || editor.kind}`} product={product} versionId={versionId} {...editor} onClose={() => setEditor(null)} onSaved={(saved) => {
      const data = resource.data!;
      resource.setState({ data: { ...data, items: [...data.items.filter((item) => item.id !== saved.id), saved] }, loading: false, error: '' });
      setEditor(null);
    }} />}
  </div>;
}
