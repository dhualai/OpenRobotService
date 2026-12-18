export type RelGroup = { name: string; items: string[] };
export type RelSection = { name: string; groups: RelGroup[] };

export type StaticVersion = {
  id: string;
  label: string;
  date: string;
  early: boolean;
  planned: boolean;
  has_snapshot: boolean;
  tags: string[];
  tag_alias: string | null;
};

export type StaticPage = {
  route: string;
  name: string;
  group: string;
  segments: [number, number][];
  first: string;
  last: string;
  removed: boolean;
};

export type StaticData = {
  latest_version: string;
  platformOrder: string[];
  groups: string[];
  versions: StaticVersion[];
  earlySections: Record<string, RelSection[]>;
  pages: StaticPage[];
  featurePages: Record<string, string[]>;
};

export type ReleaseSummaryLite = {
  version_id: string;
  release_date: string;
  counts: { total: number; requirement: number; bug: number };
};

export type VersionItem = StaticVersion & {
  index: number;
  key: string;
  release?: ReleaseSummaryLite;
  sections: RelSection[];
};

export type OverviewFeature = {
  id: string;
  platform: string;
  name: string;
  scope: string;
  evidence: string;
  firstIndex: number | null;
  pages: string[];
};
