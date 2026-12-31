import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ChevronDown, Search } from 'lucide-react';
import { Navbar } from 'tdesign-mobile-react';
import ReactMarkdown from 'react-markdown';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import './UspReleaseNotes.css';

type Release = { version_id: string; published_at: string; content: string };
const request = createRequest(API_CONFIG.CALL.BASE_URL, 'USP 发布说明');

export default function UspReleaseNotes() {
  const navigate = useNavigate();
  const { key } = useLocation();
  const [items, setItems] = useState<Release[]>();
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<string | null>();
  const [error, setError] = useState(false);
  useEffect(() => {
    let active = true;
    setError(false);
    request<{ items: Release[] }>('/usp-releases', { skipCache: true })
      .then(data => { if (active) setItems(data.items); })
      .catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [attempt]);

  const term = query.trim().toLowerCase();
  const versions = items?.filter(item =>
    ('v' + item.version_id + ' ' + item.content).toLowerCase().includes(term));
  const current = selected === undefined ? versions?.[0]?.version_id : selected;

  return <div className="chat-view usp-notes">
    <Navbar title="USP 发布说明" fixed leftArrow onLeftClick={() => key === 'default' ? navigate('/call', { replace: true }) : navigate(-1)} />
    <main className="page-container usp-notes__scroll">
      <div className="usp-notes__body">
        <header>
          <h1>版本更新记录</h1>
          <p>查看各版本新增的功能、使用体验改进和问题修复。</p>
        </header>
        {!!items?.length && <label className="usp-notes__search">
          <Search size={17} />
          <input type="search" aria-label="搜索版本或功能" placeholder="搜索版本号或功能名称" value={query}
            onChange={e => { setQuery(e.target.value); setSelected(undefined); }} />
        </label>}
        {error ? <p role="alert">加载失败，请检查网络。 <button onClick={() => setAttempt(n => n + 1)}>重试</button></p>
          : !versions ? <p role="status">正在加载发布说明…</p>
          : !versions.length ? <p role="status">{items?.length ? '没有找到匹配的版本或功能。' : '暂无已发布的 USP 说明。'}</p>
          : versions.map(item => {
            const open = current === item.version_id;
            return <article key={item.version_id}>
              <button type="button" aria-expanded={open} className="usp-notes__version"
                onClick={() => setSelected(open ? null : item.version_id)}>
                <strong>USP {/^v/i.test(item.version_id) ? '' : 'v'}{item.version_id}</strong>
                <time dateTime={item.published_at}>{new Date(item.published_at).toLocaleDateString('zh-CN')}</time>
                <ChevronDown size={18} />
              </button>
              {open && <div className="usp-notes__content">
                <ReactMarkdown skipHtml allowedElements={['h1','h2','h3','h4','p','strong','em','ol','ul','li','br','code']} unwrapDisallowed>
                  {item.content}
                </ReactMarkdown>
              </div>}
            </article>;
          })}
      </div>
    </main>
  </div>;
}
