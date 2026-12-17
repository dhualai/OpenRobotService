// 资源管理 - 从 HelpDesk DocumentManagement 迁移（33KB 原文件）
import { useState, useEffect } from 'react';
import { Button, Loading, Toast } from 'tdesign-mobile-react';
import { createRequest, getToken } from '@/api/client';
import API_CONFIG from '@/config/api';
import { formatDateTime } from '@/shared/utils/url';
import { normalizeList } from '@/shared/utils/list';

interface ResourceItem { id: string; name: string; type: 'file' | 'folder'; size?: number; updated_at: string; }

/** fetch + Blob 下载：用 Authorization Header 替代 URL ?token=，
 *  这样 ALLOW_JWT_QUERY_PARAM=False 后下载仍能正常工作。 */
async function downloadWithAuth(url: string, fileName: string) {
  const token = getToken();
  const res = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) throw new Error(`下载失败: ${res.status} ${res.statusText}`);
  const blob = await res.blob();
  const blobUrl = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = blobUrl;
  a.download = fileName;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(blobUrl);
}

export default function ResourceManage() {
  const [items, setItems] = useState<ResourceItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [path, setPath] = useState<string[]>([]);
  const request = createRequest(API_CONFIG.ADMIN.BASE_URL, 'Admin');

  const fetchItems = async (folderPath: string[] = []) => {
    setLoading(true);
    try {
      const folderParam = folderPath.length > 0 ? `?folder=${encodeURIComponent(folderPath.join('/'))}` : '';
      const data = await request(`/resource-manager/resources/${folderParam}`);
      setItems(normalizeList<ResourceItem>(data));
    } catch (err) { Toast({ message: String(err), theme: 'error' }); }
    finally { setLoading(false); }
  };

  useEffect(() => { fetchItems(); }, []);

  const navigateTo = async (item: ResourceItem) => {
    if (item.type === 'folder') {
      const newPath = [...path, item.name];
      setPath(newPath);
      fetchItems(newPath);
    } else {
      try {
        await downloadWithAuth(
          `${API_CONFIG.ADMIN.BASE_URL}/resource-manager/resources/${item.id}/download`,
          item.name,
        );
      } catch (err) {
        Toast({ message: String(err), theme: 'error' });
      }
    }
  };

  const goBack = () => {
    const newPath = path.slice(0, -1);
    setPath(newPath);
    fetchItems(newPath);
  };

  return (
    <div style={{ padding: 16 }}>
      <div style={{ marginBottom: 12 }}>
        {path.length > 0 && (
          <Button size="small" variant="outline" onClick={goBack}>← 返回上级</Button>
        )}
        <span style={{ marginLeft: 8, color: '#999', fontSize: 13 }}>/{path.join('/') || '根目录'}</span>
      </div>
      {loading ? <Loading text="加载中..." /> : (
        items.map((item) => (
          <div key={item.id} onClick={() => navigateTo(item)} style={{ background: '#fff', borderRadius: 8, padding: 14, marginBottom: 10, boxShadow: '0 1px 3px rgba(0,0,0,0.06)', cursor: 'pointer' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span>{item.type === 'folder' ? '📁' : '📄'}</span>
                <span style={{ fontWeight: 500 }}>{item.name}</span>
              </div>
              <div style={{ fontSize: 12, color: '#999' }}>
                {item.size ? `${(item.size / 1024).toFixed(1)} KB` : ''}
              </div>
            </div>
            <div style={{ fontSize: 12, color: '#bbb', marginTop: 4 }}>{formatDateTime(item.updated_at)}</div>
          </div>
        ))
      )}
    </div>
  );
}
