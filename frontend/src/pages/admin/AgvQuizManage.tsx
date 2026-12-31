import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button, Collapse, CollapsePanel, Navbar, Switch, Toast, Upload } from 'tdesign-mobile-react';
import { Download, FileSpreadsheet, Play, RefreshCw } from 'lucide-react';
import { downloadQuizTemplate, importQuizQuestions, listQuizQuestions, updateQuizQuestion, type AdminQuizQuestion } from '@/api/agvQuizAdmin';
import './agv-quiz-manage.css';

/** 关卡主题名（与游戏页一致） */
const LEVEL_NAMES = [
  '入库区', '产线区', '充电区', '调度区', '导航区',
  '安全区', '通信区', '维护区', '国标区', '车型区',
];

export default function AgvQuizManage() {
  const navigate = useNavigate();
  const [items, setItems] = useState<AdminQuizQuestion[]>([]);
  const [loading, setLoading] = useState(true);
  const [importing, setImporting] = useState(false);

  const handleBack = useCallback(() => {
    if (window.history.length > 1) {
      navigate(-1);
    } else {
      navigate('/admin/entries', { replace: true });
    }
  }, [navigate]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await listQuizQuestions();
      setItems(result.items);
    } catch (err) {
      Toast({ message: `加载失败：${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const handleUpload = useCallback(async (file: File) => {
    setImporting(true);
    try {
      const result = await importQuizQuestions(file);
      Toast({ message: `导入成功：${result.imported} 题（${result.levels} 关）`, theme: 'success' });
      await load();
    } catch (err) {
      Toast({ message: `导入失败：${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setImporting(false);
    }
  }, [load]);

  const handleToggle = useCallback(async (question: AdminQuizQuestion, enabled: boolean) => {
    try {
      await updateQuizQuestion(question.id, { enabled });
      setItems((prev) => prev.map((q) => (q.id === question.id ? { ...q, enabled } : q)));
      Toast({ message: enabled ? '已启用' : '已停用', theme: 'success' });
    } catch (err) {
      Toast({ message: `操作失败：${err instanceof Error ? err.message : ''}`, theme: 'error' });
    }
  }, []);

  const grouped = useMemo(() => {
    const map = new Map<number, AdminQuizQuestion[]>();
    for (const item of items) {
      const list = map.get(item.level) ?? [];
      list.push(item);
      map.set(item.level, list);
    }
    return Array.from(map.entries()).sort((a, b) => a[0] - b[0]);
  }, [items]);

  return (
    <div className="agv-manage">
      <Navbar title="AGV 阳光保卫战 · 题库" fixed leftArrow onLeftClick={handleBack} />

      <section className="agv-manage__toolbar">
        <Upload
          accept=".xlsx,.xlsm"
          max={1}
          onSuccess={({ fileList }) => {
            const file = fileList?.[0]?.raw;
            if (file) void handleUpload(file);
          }}
        >
          <Button theme="primary" loading={importing} icon={<FileSpreadsheet size={16} />}>
            {importing ? '导入中…' : '上传 Excel 导入'}
          </Button>
        </Upload>
        <Button theme="default" icon={<Download size={16} />} onClick={() => { void downloadQuizTemplate(); }}>
          下载模板
        </Button>
        <Button theme="default" variant="outline" icon={<RefreshCw size={16} />} onClick={() => { void load(); }}>
          刷新
        </Button>
      </section>

      <div className="agv-manage__tips">
        模板列：关卡｜题号｜题干｜选项A~D｜正确答案（多选逗号分隔）｜解析｜题型。
        导入为全量替换，须恰好 10 关 × 10 题。
      </div>

      {loading ? (
        <div className="agv-loading">加载中…</div>
      ) : grouped.length === 0 ? (
        <div className="agv-manage__empty">
          <FileSpreadsheet size={36} strokeWidth={1.5} />
          <p>题库为空</p>
          <span>请先下载模板填写 100 题后导入</span>
        </div>
      ) : (
        <Collapse defaultExpandAll>
          {grouped.map(([level, questions]) => (
            <CollapsePanel key={level} value={String(level)} header={
              <span className="agv-manage__level">
                第 {level} 关 · {LEVEL_NAMES[level - 1] ?? ''}
                <em>{questions.length} 题 · 启用 {questions.filter((q) => q.enabled).length}</em>
              </span>
            }>
              <ol className="agv-manage__list">
                {questions.sort((a, b) => a.seq - b.seq).map((question) => (
                  <li key={question.id} className={!question.enabled ? 'is-off' : ''}>
                    <div className="agv-manage__q-head">
                      <span className="agv-manage__q-no">Q{question.seq}</span>
                      <span className="agv-manage__q-type">
                        {question.payload.question_type === 'multiple_choice' ? '多选' : '单选'}
                      </span>
                      <span className="agv-manage__q-ans">答案 {question.payload.correct_keys.join('/')}</span>
                      <Switch
                        size="small"
                        value={question.enabled}
                        onChange={(value) => { void handleToggle(question, Boolean(value)); }}
                        aria-label={`启用第${level}关第${question.seq}题`}
                      />
                    </div>
                    <div className="agv-manage__q-stem">{question.payload.stem}</div>
                    {question.payload.explanation && (
                      <div className="agv-manage__q-explain">解析：{question.payload.explanation}</div>
                    )}
                  </li>
                ))}
              </ol>
            </CollapsePanel>
          ))}
        </Collapse>
      )}

      <div className="agv-manage__footer">
        <Play size={13} />
        游戏入口：学习中心 → AGV 阳光保卫战
      </div>
    </div>
  );
}
