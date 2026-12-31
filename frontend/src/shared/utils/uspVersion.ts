export const USP_BASE_YEAR = 2024;
export type UspCalendarVersion = { version: string; status: '历史' | '当前' | '计划中' };

const calendarFormatter = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: 'numeric', day: 'numeric',
});

function calendarDate(date: Date) {
  const parts = new Map(calendarFormatter.formatToParts(date).map((part) => [part.type, part.value]));
  return { year: Number(parts.get('year')), month: Number(parts.get('month')) - 1, day: Number(parts.get('day')) };
}

const CHINA_OFFSET = 8 * 60 * 60 * 1000;
const DAY = 24 * 60 * 60 * 1000;
const WEEK = 7 * DAY;

function calendarMonday(local: Date): Date {
  const monday = new Date(local);
  monday.setUTCDate(local.getUTCDate() - (local.getUTCDay() + 6) % 7);
  return monday;
}

export function uspVersionSchedule(start?: string | null) {
  const timestamp = Date.parse(start ?? '');
  if (!Number.isFinite(timestamp)) return null;
  const monday = calendarMonday(new Date(timestamp + CHINA_OFFSET)).getTime();
  const formatDay = (offset: number) => new Date(monday + offset * DAY).toISOString().slice(0, 10).replace(/-/g, '.');
  return {
    development: `${formatDay(0)} ～ ${formatDay(6)}`,
    testing: `${formatDay(7)} ～ ${formatDay(13)}`,
  };
}

function developmentStart(date: Date): Date {
  const local = new Date(date.getTime() + CHINA_OFFSET);
  const monday = calendarMonday(local);
  monday.setUTCHours(9, 0, 0, 0);
  if (monday.getTime() > local.getTime()) monday.setUTCDate(monday.getUTCDate() - 7);
  return new Date(monday.getTime() - CHINA_OFFSET);
}

export function nextUspVersionRefresh(date: Date): Date {
  return new Date(developmentStart(date).getTime() + WEEK);
}

export function uspVersionForDate(date: Date): string {
  const { year, month, day } = calendarDate(developmentStart(date));
  if (year < USP_BASE_YEAR) return '0.0.0';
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
  const start = developmentStart(today);
  const { year, month, day } = calendarDate(start);
  const nextMonth = new Date(Date.UTC(year, month + 1, 1));
  const endYear = nextMonth.getUTCFullYear();
  const endMonth = nextMonth.getUTCMonth();
  const endDay = Math.min(day, new Date(Date.UTC(endYear, endMonth + 1, 0)).getUTCDate());
  const end = Date.UTC(endYear, endMonth, endDay, 1);
  const versions: UspCalendarVersion[] = [];

  for (let cursor = Date.UTC(USP_BASE_YEAR, 0, 1, 1); cursor <= end; cursor += WEEK) {
    const version = uspVersionForDate(new Date(cursor));
    versions.push({ version, status: version === current ? '当前' : cursor > start.getTime() ? '计划中' : '历史' });
  }
  return versions.reverse();
}
