import { kbImgSrc, kbMediaUrl } from '../kb';

describe('kbImgSrc（知识库图片 URL）', () => {
  const mdPath = 'team/kb_supplement/x.md';

  it('库内相对路径 → 后台媒体代理（带登录态）', () => {
    expect(kbImgSrc(mdPath, 'media/a.png')).toBe(
      kbMediaUrl('team/kb_supplement/media/a.png'),
    );
    expect(kbImgSrc(mdPath, './media/a.png')).toBe(
      kbMediaUrl('team/kb_supplement/media/a.png'),
    );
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
