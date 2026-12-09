import { useCallback } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { kbHref, kbImgSrc } from '@/api/kb';
import { fetchUspKnowledgeRelease } from '@/api/usp';
import { UspResourceState } from './UspCard';
import { useUspResource } from './uspResource';

export default function UspKnowledgeRelease({ versionId }: { versionId: string }) {
  const load = useCallback(() => fetchUspKnowledgeRelease(versionId), [versionId]);
  const resource = useUspResource(load);
  const document = resource.data;
  return <>
    <UspResourceState {...resource} label="知识库版本说明" />
    {document && (document.content?.trim() ? <>
      {document.date && <p className="usp-hint">版本文档日期：{document.date}</p>}
      <div className="usp-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={{
        img: ({ src, alt }) => <img src={kbImgSrc(document.path || '', String(src || ''), document.media_sigs)} alt={alt || ''} loading="lazy" />,
        a: ({ href, children }) => <a href={kbHref(document.path || '', String(href || ''), document.media_sigs)} target="_blank" rel="noopener noreferrer">{children}</a>,
      }}>{document.content}</ReactMarkdown></div>
    </> : <p className="usp-empty">该版本暂无 Release 说明</p>)}
  </>;
}
