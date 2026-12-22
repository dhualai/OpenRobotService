import { useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Form } from 'antd';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '@/api/learning';
import ArticleMediaEditor, { ArticleMediaGallery } from '../ArticleMedia';
import ArticleFields from '../ArticleFields';
import { ArticleReading } from '../LearningPreview';

vi.mock('@/api/learning', async (original) => ({ ...await original<typeof import('@/api/learning')>(),
  uploadLearningMedia: vi.fn(), getLearningMediaUrl: vi.fn() }));

const image = { id: `${'a'.repeat(32)}.png`, kind: 'image' as const, name: '检查图.png', caption: '接线示意' };
const video = { id: `${'b'.repeat(32)}.mp4`, kind: 'video' as const, name: '操作视频.mp4', caption: '' };

beforeEach(() => {
  vi.clearAllMocks();
  URL.createObjectURL = vi.fn(() => 'blob:uploaded-media');
  URL.revokeObjectURL = vi.fn();
  vi.mocked(api.getLearningMediaUrl).mockResolvedValue({ url: 'https://storage.example/signed' });
});

describe('文章人工媒体', () => {
  it('上传后追加而非替换已有内容，并支持说明和移除', async () => {
    vi.mocked(api.uploadLearningMedia).mockResolvedValue(video);
    const changed = vi.fn();
    const busy = vi.fn();
    const { rerender } = render(<ArticleMediaEditor articleId="article-1" value={[image]} onChange={changed} onBusyChange={busy} />);
    const file = new File(['video'], '操作视频.mp4', { type: 'video/mp4' });
    fireEvent.change(screen.getByLabelText('上传图片或视频'), { target: { files: [file] } });
    await waitFor(() => expect(changed).toHaveBeenCalledWith([image, video]));
    expect(api.uploadLearningMedia).toHaveBeenCalledWith('article-1', file, undefined);
    expect(busy).toHaveBeenLastCalledWith(false);
    rerender(<ArticleMediaEditor articleId="article-1" value={[image, video]} onChange={changed} />);
    fireEvent.change(screen.getByRole('textbox', { name: '媒体说明1' }), { target: { value: '人工补充说明' } });
    expect(changed).toHaveBeenLastCalledWith([{ ...image, caption: '人工补充说明' }, video]);
    fireEvent.click(screen.getByRole('button', { name: '移除媒体1' }));
    expect(changed).toHaveBeenLastCalledWith([video]);
    await waitFor(() => expect(screen.queryByLabelText('正在加载操作视频.mp4')).not.toBeInTheDocument());
  });

  it('上传失败保留已有媒体并允许重试', async () => {
    vi.mocked(api.uploadLearningMedia).mockRejectedValueOnce(new Error('上传失败'));
    const changed = vi.fn();
    render(<ArticleMediaEditor articleId="article-1" value={[image]} onChange={changed} />);
    fireEvent.change(screen.getByLabelText('上传图片或视频'), { target: { files: [new File(['x'], 'test.png')] } });
    expect(await screen.findByRole('alert')).toHaveTextContent('上传失败');
    expect(changed).not.toHaveBeenCalled();
    expect(screen.getByText('检查图.png')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '添加图片 / 视频' })).toBeEnabled();
  });

  it('预览同时显示图片和可播放视频，使用授权后的临时地址', async () => {
    const { container } = render(<ArticleMediaGallery articleId="article-1" reviewId="123" media={[image, video]} />);
    expect(await screen.findByAltText('接线示意')).toHaveAttribute('src', 'https://storage.example/signed');
    await waitFor(() => expect(container.querySelector('video')).toHaveAttribute('controls'));
    expect(container.querySelector('video')).toHaveAttribute('preload', 'metadata');
    expect(api.getLearningMediaUrl).toHaveBeenCalledWith('article-1', image.id, '123');
    expect(api.getLearningMediaUrl).toHaveBeenCalledWith('article-1', video.id, '123');
  });

  it('文章阅读时将图片插入正文中间而不是统一放在末尾', async () => {
    render(<ArticleReading article={{
      title: '充电故障排查', category: '设备维护', tags: [], summary: '先检查供电。', applicability: '适用于断电维护。',
      key_points: [{ text: '确认供电正常。' }], method: '再检查充电触点。', cautions: '不得带电操作。', example: '现场示例。', media: [image],
    }} articleId="article-1" />);

    await screen.findByAltText('接线示意');
    expect(screen.getAllByRole('heading').map((heading) => heading.textContent)).toEqual([
      '充电故障排查', '知识结论', '适用条件', '核心知识点', '图片与视频', '关键方法', '注意事项', '简短示例',
    ]);
  });

  it('编辑正文时在光标位置插入图片标记并保存到文章媒体列表', async () => {
    vi.mocked(api.uploadLearningMedia).mockResolvedValue(image);
    const changed = vi.fn();
    let form!: ReturnType<typeof Form.useForm>[0];
    function Editor() {
      [form] = Form.useForm();
      return <Form form={form} initialValues={{
        title: '标题', category: '分类', summary: '先检查再确认', applicability: '', key_points: [{ id: 'KP1', text: '核心知识点' }],
        method: '', cautions: '', example: '', media: [],
      }}><ArticleFields form={form} articleId="article-1" onContentChanged={changed} /></Form>;
    }

    render(<Editor />);
    const user = userEvent.setup();
    const summary = screen.getByLabelText('知识结论') as HTMLTextAreaElement;
    ['知识结论', '适用条件', '核心知识点 1', '操作方法', '注意事项', '示例'].forEach((label) => {
      expect(screen.getByRole('button', { name: `在${label}中插入图片` })).toBeInTheDocument();
    });
    await user.click(summary);
    summary.setSelectionRange(3, 3);
    fireEvent.select(summary);
    await user.click(screen.getByRole('button', { name: '在知识结论中插入图片' }));
    await user.upload(screen.getByLabelText('上传知识结论中的图片'), new File(['image'], '检查图.png', { type: 'image/png' }));
    await waitFor(() => {
      expect(api.uploadLearningMedia).toHaveBeenCalled();
      expect(form.getFieldValue('media')).toEqual([image]);
      expect(summary).toHaveValue('先检查![接线示意](media://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.png)再确认');
      expect(screen.getByRole('button', { name: '在知识结论中插入图片' })).toBeEnabled();
    });

    expect(form.getFieldValue('summary')).toBe('先检查![接线示意](media://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.png)再确认');
    expect(changed).toHaveBeenCalled();
  });

  it('阅读文章时按正文中的图片标记在原位置渲染图片', async () => {
    render(<ArticleReading article={{
      title: '充电故障排查', category: '设备维护', tags: [],
      summary: '先检查![接线示意](media://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.png)再确认。',
      applicability: '', key_points: [], method: '', cautions: '', example: '',
      media: [image],
    }} articleId="article-1" />);

    expect(await screen.findByAltText('接线示意')).toHaveAttribute('src', 'https://storage.example/signed');
    expect(api.getLearningMediaUrl).toHaveBeenCalledWith('article-1', image.id, undefined);
    expect(screen.queryByRole('heading', { name: '图片与视频' })).not.toBeInTheDocument();
  });

  it('审核人尚未保存的上传使用本地预览，不提前访问文章版本中的私有媒体', async () => {
    vi.mocked(api.uploadLearningMedia).mockResolvedValue(image);
    function Editor() {
      const [media, setMedia] = useState<api.ArticleMedia[]>([]);
      return <ArticleMediaEditor articleId="article-1" reviewId="123" value={media} onChange={setMedia} />;
    }
    const { unmount } = render(<Editor />);
    fireEvent.change(screen.getByLabelText('上传图片或视频'), { target: { files: [new File(['x'], '检查图.png')] } });
    expect(await screen.findByAltText('接线示意')).toHaveAttribute('src', 'blob:uploaded-media');
    expect(api.getLearningMediaUrl).not.toHaveBeenCalled();
    unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:uploaded-media');
  });
});
