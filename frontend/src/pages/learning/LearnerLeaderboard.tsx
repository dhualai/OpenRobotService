import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Loading, Navbar } from 'tdesign-mobile-react';
import { listLearningLeaderboard, type LearningLeaderboardPage } from '@/api/learner';
import './learner.css';

const completionTime = new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'medium', timeStyle: 'medium', hourCycle: 'h23',
});

export default function LearnerLeaderboard() {
  const navigate = useNavigate();
  const [page, setPage] = useState(1);
  const [reload, setReload] = useState(0);
  const [result, setResult] = useState<LearningLeaderboardPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setFailed(false);
    listLearningLeaderboard(page).then((response) => {
      if (active) setResult(response);
    }).catch(() => {
      if (active) setFailed(true);
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [page, reload]);

  return (
    <div className="learner-home">
      <Navbar title="学习任务" fixed leftArrow onLeftClick={() => navigate('/tasks/learning', { replace: true })} />
      <section className="learner-leaderboard">
        <h1>学习排行榜</h1>
        <p>完成全部当前开放的题目即可上榜，越早完成排名越高。</p>
        {loading ? <Loading text="加载中…" /> : failed ? (
          <div className="learner-empty" role="alert">
            <p>排行榜加载失败</p>
            <button type="button" className="learner-refresh" onClick={() => setReload((count) => count + 1)}>重新加载</button>
          </div>
        ) : result && (
          <>
            {result.items.length ? (
              <table className="learner-leaderboard__table" aria-label="完成排名">
                <thead><tr><th scope="col">名次</th><th scope="col">姓名</th><th scope="col">完成时间</th></tr></thead>
                <tbody>
                  {result.items.map((entry) => (
                    <tr key={entry.rank}>
                      <td>{entry.rank}</td>
                      <td>{entry.name}</td>
                      <td><time dateTime={entry.completed_at}>{completionTime.format(new Date(entry.completed_at))}</time></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : <div className="learner-empty"><p>{page === 1 ? '还没有用户完成全部题目' : '此页暂无排名'}</p></div>}
            {(page > 1 || result.has_next) && (
              <div className="learner-leaderboard__pagination">
                <button type="button" className="learner-refresh" disabled={page === 1} onClick={() => setPage((current) => current - 1)}>上一页</button>
                <button type="button" className="learner-refresh" disabled={!result.has_next} onClick={() => setPage((current) => current + 1)}>下一页</button>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}
