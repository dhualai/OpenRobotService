export const USP_BASE_YEAR = 2024;
export type UspCalendarVersion = { version: string; status: '历史' | '当前' | '计划中' };

const calendarFormatter = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: 'numeric', day: 'numeric',
});

function calendarDate(date: Date) {
  const parts = new Map(calendarFormatter.formatToParts(date).map((part) => [part.type, part.value]));
  return { year: Number(parts.get('year')), month: Number(parts.get('month')) - 1, day: Number(parts.get('day')) };
}

export function uspVersionForDate(date: Date): string {
  const { year, month, day } = calendarDate(date);
  return `${year - USP_BASE_YEAR}.${month}.${Math.floor((day - 1) / 7)}`;
}

export function uspVersionStatus(version: string, today: Date): UspCalendarVersion['status'] {
  const current = uspVersionForDate(today).split('.').map(Number);
  const parts = version.split('.').map(Number);
  for (let index = 0; index < 3; index += 1) {
    if (parts[index] !== current[index]) return parts[index] > current[index] ? '计划中' : '历史';
  }
  return '当前';
}

export function listUspVersions(today: Date): UspCalendarVersion[] {
  const current = uspVersionForDate(today);
  const { year, month, day } = calendarDate(today);
  const nextMonth = new Date(Date.UTC(year, month + 1, 1));
  const endYear = nextMonth.getUTCFullYear();
  const endMonth = nextMonth.getUTCMonth();
  const endDay = Math.min(day, new Date(Date.UTC(endYear, endMonth + 1, 0)).getUTCDate());
  const end = Date.UTC(endYear, endMonth, endDay);
  const now = Date.UTC(year, month, day);
  const versions: UspCalendarVersion[] = [];

  for (let versionYear = USP_BASE_YEAR; versionYear <= endYear; versionYear += 1) {
    for (let versionMonth = 0; versionMonth < 12; versionMonth += 1) {
      const days = new Date(Date.UTC(versionYear, versionMonth + 1, 0)).getUTCDate();
      for (let firstDay = 1; firstDay <= days; firstDay += 7) {
        const start = Date.UTC(versionYear, versionMonth, firstDay);
        if (start > end) continue;
        const version = `${versionYear - USP_BASE_YEAR}.${versionMonth}.${Math.floor((firstDay - 1) / 7)}`;
        versions.push({ version, status: version === current ? '当前' : start > now ? '计划中' : '历史' });
      }
    }
  }
  return versions.reverse();
}
