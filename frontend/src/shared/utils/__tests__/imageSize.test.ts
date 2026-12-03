import { isLowResolutionSize, LOW_RES_LONG_SIDE } from '../imageCompress';

describe('isLowResolutionSize', () => {
  it('长边小于阈值判为低分辨率（如 242×527 的地图截图）', () => {
    expect(isLowResolutionSize({ w: 242, h: 527 })).toBe(true);
    expect(isLowResolutionSize({ w: LOW_RES_LONG_SIDE - 1, h: 100 })).toBe(true);
  });

  it('长边达到阈值不算低分辨率', () => {
    expect(isLowResolutionSize({ w: LOW_RES_LONG_SIDE, h: 100 })).toBe(false);
    expect(isLowResolutionSize({ w: 1920, h: 1080 })).toBe(false);
  });

  it('尺寸未知（解码失败）不提示', () => {
    expect(isLowResolutionSize(null)).toBe(false);
  });
});
