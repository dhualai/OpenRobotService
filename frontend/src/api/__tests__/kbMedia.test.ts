import { kbImgSrc, kbMediaUrl } from '../kb';

describe('kbImgSrc（知识库图片 URL）', () => {
  const mdPath = 'kb_supplement/x.md';
  const sig = 'exp=1799999999&sig=abc123';

  it('库内相对路径 → 后台媒体代理（带短时签名，不带 JWT）', () => {
    const out = kbImgSrc(mdPath, 'media/a.png', {
      'kb_supplement/media/a.png': sig,
    });
    expect(out).toBe(kbMediaUrl('kb_supplement/media/a.png', sig));
    expect(out).toContain('&exp=');
    expect(out).toContain('&sig=');
    expect(out).not.toContain('token=');
  });

  it('没有签名时只走代理（不拼 token）', () => {
    const out = kbImgSrc(mdPath, './media/a.png');
    expect(out).toBe(kbMediaUrl('kb_supplement/media/a.png'));
    expect(out).not.toContain('token=');
  });

  it('外链原样直显（不套库内代理，否则 404 裂图）', () => {
    const url = 'https://wdcdn.qpic.cn/xxx?w=2466&h=931&type=image/png';
    expect(kbImgSrc(mdPath, url)).toBe(url);
    expect(kbImgSrc(mdPath, 'http://cdn.example.com/a.png')).toBe('http://cdn.example.com/a.png');
  });

  it('protocol-relative 与 data URI 原样直显', () => {
    expect(kbImgSrc(mdPath, '//cdn.example.com/a.png')).toBe('//cdn.example.com/a.png');
    expect(kbImgSrc(mdPath, 'data:image/png;base64,AAAA')).toBe('data:image/png;base64,AAAA');
  });
});
