// AGV 阳光保卫战 — 植物大战僵尸玩法的答题小游戏
// 向日葵产阳光 → 点击阳光弹题（100 题随机抽）→ 答对得阳光、答错阳光消失
// 阳光种植向日葵/豌豆射手防守僵尸；撑过全部 8 波并清场即通关，僵尸入侵或植物全灭即失败
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button, Loading, Navbar, Popup, Toast } from 'tdesign-mobile-react';
import { ArrowLeft, RotateCcw, Star, Sun, Swords, Trophy, X } from 'lucide-react';
import {
  finishPvzGame,
  getPvzLeaderboard,
  getPvzQuestion,
  startPvzGame,
  submitPvzAnswer,
  type PvzFinishResult,
  type PvzLeaderboard,
  type PvzQuestion,
} from '@/api/pvzQuiz';
import {
  FIRE_INTERVAL,
  PEASHOOTER_COST,
  PLANT_HP,
  SUNFLOWER_COST,
  SUN_INTERVAL,
  TICK_MS,
  TOTAL_WAVES,
  initialSim,
  stepSim,
  type PlantType,
  type SimState,
} from './agv-pvz-sim';
import './agv-pvz.css';
import AgvPvzScene from './AgvPvzScene';
import { PeashooterArt, SunflowerArt } from './agv-pvz-art';

// ============ 主组件 ============

export default function AgvPvzGame() {
  const navigate = useNavigate();
  const playIdRef = useRef('');
  const pausedRef = useRef(false);
  const startedRef = useRef(false);
  const finishedRef = useRef(false);
  const [sim, setSim] = useState<SimState>(() => initialSim(100));
  const [earnedSun, setEarnedSun] = useState(0);   // 累计赚取阳光（后端 sun_total，不含开局赠送）
  const [started, setStarted] = useState(false);
  const [loading, setLoading] = useState(true);
  const [startError, setStartError] = useState('');
  const [selected, setSelected] = useState<PlantType | null>(null);
  const [question, setQuestion] = useState<PvzQuestion | null>(null);
  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [finish, setFinish] = useState<PvzFinishResult | null>(null);
  const [finishClosed, setFinishClosed] = useState(false);   // 结算弹窗关闭开关（可从 HUD 重新打开）
  const [board, setBoard] = useState<PvzLeaderboard | null>(null);
  const [boardOpen, setBoardOpen] = useState(false);

  const startGame = useCallback(async () => {
    setLoading(true);
    setStartError('');
    try {
      const res = await startPvzGame();
      playIdRef.current = res.play_id;
      setSim(initialSim(res.initial_sun));
      setEarnedSun(0);
      setStarted(true);
    } catch (err) {
      setStartError(err instanceof Error ? err.message : '');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;
    void startGame();
  }, [startGame]);

  // 游戏主循环：200ms 一步
  useEffect(() => {
    if (!started || sim.over) return;
    const timer = window.setInterval(() => {
      if (pausedRef.current) return;
      const now = Date.now();
      setSim(prev => stepSim(prev, now));
    }, TICK_MS);
    return () => window.clearInterval(timer);
  }, [started, sim.over]);

  // 植物全灭 / 僵尸入侵 / 通关 → 提交结算
  useEffect(() => {
    if (!sim.over || finishedRef.current || !playIdRef.current) return;
    finishedRef.current = true;
    void (async () => {
      try {
        const res = await finishPvzGame(playIdRef.current, sim.kills);
        setFinish(res);
      } catch (err) {
        Toast({ message: `结算失败：${err instanceof Error ? err.message : ''}`, theme: 'error' });
      }
    })();
  }, [sim.over, sim.kills]);

  const plantAt = (row: number, col: number) => {
    if (sim.over || pausedRef.current || !selected) return;
    const cost = selected === 'sunflower' ? SUNFLOWER_COST : PEASHOOTER_COST;
    if (sim.sunCount < cost) {
      Toast({ message: `阳光不足，需要 ${cost} 阳光`, theme: 'warning' });
      return;
    }
    if (sim.plants.some(p => p.row === row && p.col === col)) return;
    const type = selected;
    const now = Date.now();
    setSim(prev => ({
      ...prev,
      sunCount: prev.sunCount - cost,
      plants: [...prev.plants, {
        id: prev.nextId,
        type,
        row,
        col,
        hp: PLANT_HP[type],
        nextSunAt: now + SUN_INTERVAL,
        nextFireAt: now + FIRE_INTERVAL,
        lastFireAt: 0,
      }],
      nextId: prev.nextId + 1,
    }));
    setSelected(null);
  };

  /** 点击阳光 → 暂停游戏并随机抽题 */
  const collectSun = async (sunId: number) => {
    if (pausedRef.current || sim.over) return;
    pausedRef.current = true;
    setSim(prev => ({ ...prev, suns: prev.suns.map(sun => (sun.id === sunId ? { ...sun, state: 'pending' } : sun)) }));
    setSelectedKeys([]);
    try {
      const q = await getPvzQuestion();
      setQuestion(q);
    } catch (err) {
      pausedRef.current = false;
      setSim(prev => ({ ...prev, suns: prev.suns.map(sun => (sun.id === sunId ? { ...sun, state: 'idle' } : sun)) }));
      Toast({ message: `抽题失败：${err instanceof Error ? err.message : ''}`, theme: 'error' });
    }
  };

  const toggleKey = (key: string) => {
    if (question?.question_type === 'multiple_choice') {
      setSelectedKeys(prev => (prev.includes(key) ? prev.filter(k => k !== key) : [...prev, key]));
    } else {
      setSelectedKeys([key]);
    }
  };

  const submitAnswer = async () => {
    if (!question || selectedKeys.length === 0 || submitting || !playIdRef.current) return;
    setSubmitting(true);
    try {
      const res = await submitPvzAnswer(playIdRef.current, question.id, selectedKeys);
      setEarnedSun(res.sun_total);
      setSim(prev => ({
        ...prev,
        sunCount: res.is_correct ? prev.sunCount + res.gained : prev.sunCount,
        suns: prev.suns.map(sun => (sun.state === 'pending' ? { ...sun, state: res.is_correct ? 'collected' : 'lost' } : sun)),
      }));
      // 收集/碎裂动画结束后移除阳光
      window.setTimeout(() => {
        setSim(prev => ({ ...prev, suns: prev.suns.filter(sun => sun.state !== 'collected' && sun.state !== 'lost') }));
      }, 700);
      // 提交后立刻出对错（Toast 自动消失）并关闭题目弹窗回到战场
      Toast({
        message: res.is_correct
          ? `☀️ +${res.gained} 阳光${res.combo >= 2 ? ` 🔥 ×${res.combo} 连击` : ''}`
          : '☀️ 阳光消失了…',
        theme: res.is_correct ? 'success' : 'error',
      });
      closeQuestion();
    } catch (err) {
      Toast({ message: `提交失败：${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setSubmitting(false);
    }
  };

  const closeQuestion = () => {
    setSim(prev => ({ ...prev, suns: prev.suns.map(sun => (sun.state === 'pending' ? { ...sun, state: 'idle' } : sun)) }));
    setQuestion(null);
    setSelectedKeys([]);
    pausedRef.current = false;
  };

  const openBoard = async () => {
    if (pausedRef.current) return;
    pausedRef.current = true;
    setBoardOpen(true);
    try {
      setBoard(await getPvzLeaderboard());
    } catch {
      Toast({ message: '排行榜加载失败', theme: 'error' });
    }
  };

  const closeBoard = () => {
    setBoardOpen(false);
    pausedRef.current = false;
  };

  const restart = async () => {
    finishedRef.current = false;
    setFinish(null);
    setFinishClosed(false);
    setQuestion(null);
    setSelectedKeys([]);
    setSelected(null);
    pausedRef.current = false;
    await startGame();
  };

  const isMulti = question?.question_type === 'multiple_choice';
  const score = earnedSun + sim.kills * 100;   // 与后端结算口径一致：累计阳光 + 击杀×100

  return (
    <div className="pvz-page">
      <Navbar
        left={
          <span className="pvz-nav-back" role="button" onClick={() => navigate('/tasks/learning')}>
            <ArrowLeft size={20} />
          </span>
        }
        title="AGV 阳光保卫战"
      />

      {/* 顶部 HUD：积分/击杀/波次进度（阳光余额在底部种子栏，贴近种植操作） */}
      <header className="pvz-hud">
        <span className="pvz-hud__item pvz-hud__score" aria-label={`积分 ${score}`}><Star size={14} fill="currentColor" /> {score}</span>
        <span className="pvz-hud__item"><Swords size={14} /> 击杀 {sim.kills}</span>
        <span className="pvz-hud__wave" aria-label={`波次进度 ${sim.wave}/${TOTAL_WAVES}`}>
          <span className="pvz-hud__wave-text">第 {sim.wave}/{TOTAL_WAVES} 波</span>
          <span className="pvz-hud__wave-bar" aria-hidden="true"><i style={{ width: `${(sim.wave / TOTAL_WAVES) * 100}%` }} /></span>
        </span>
        <button type="button" className="pvz-hud__btn pvz-hud__btn--restart" onClick={restart} aria-label="重新开始"><RotateCcw size={16} /></button>
        <button type="button" className="pvz-hud__btn" onClick={openBoard} aria-label="排行榜"><Trophy size={16} /></button>
        {finish && finishClosed && (
          <button type="button" className="pvz-hud__btn pvz-hud__btn--finish" onClick={() => setFinishClosed(false)} aria-label="查看结算">🏁</button>
        )}
      </header>

      {loading && !started && <div className="pvz-loading"><Loading text="正在开垦草坪…" /></div>}
      {!loading && !started && startError && (
        <div className="pvz-start-error">
          <p>开局失败：{startError}</p>
          <Button theme="primary" onClick={startGame}>重试</Button>
        </div>
      )}

      {started && (
        <>
          {/* 场景：PixiJS 渲染（无 WebGL 自动回退 DOM） */}
          <AgvPvzScene sim={sim} selected={selected} onPlantAt={plantAt} onCollectSun={collectSun} />

          {/* 底部种子栏：阳光余额 + 种子卡（买不起显示还差多少） */}
          <footer className="pvz-seeds">
            <div className="pvz-seeds__bank" aria-label={`阳光 ${sim.sunCount}`}>
              <Sun size={22} fill="currentColor" />
              <span className="pvz-seeds__bank-num">{sim.sunCount}</span>
              <span className="pvz-seeds__bank-label">阳光</span>
            </div>
            <button
              type="button"
              className={`pvz-seed ${selected === 'sunflower' ? 'is-selected' : ''} ${sim.sunCount < SUNFLOWER_COST ? 'is-poor' : ''}`}
              onClick={() => setSelected(selected === 'sunflower' ? null : 'sunflower')}
              aria-label="选择向日葵"
            >
              <span className="pvz-seed__art" aria-hidden="true"><SunflowerArt /></span>
              <span className="pvz-seed__cost"><Sun size={11} fill="currentColor" /> {SUNFLOWER_COST}</span>
              {sim.sunCount < SUNFLOWER_COST && <span className="pvz-seed__lack">还差 {SUNFLOWER_COST - sim.sunCount}</span>}
            </button>
            <button
              type="button"
              className={`pvz-seed ${selected === 'peashooter' ? 'is-selected' : ''} ${sim.sunCount < PEASHOOTER_COST ? 'is-poor' : ''}`}
              onClick={() => setSelected(selected === 'peashooter' ? null : 'peashooter')}
              aria-label="选择豌豆射手"
            >
              <span className="pvz-seed__art" aria-hidden="true"><PeashooterArt /></span>
              <span className="pvz-seed__cost"><Sun size={11} fill="currentColor" /> {PEASHOOTER_COST}</span>
              {sim.sunCount < PEASHOOTER_COST && <span className="pvz-seed__lack">还差 {PEASHOOTER_COST - sim.sunCount}</span>}
            </button>
            <span className="pvz-seeds__tip">点阳光答题赚阳光 → 种植物守草坪，撑过 {TOTAL_WAVES} 波即通关</span>
          </footer>
        </>
      )}

      {/* 答题弹层 */}
      <Popup visible={!!question} onClose={() => undefined} placement="center">
        {question && (
          <div className="pvz-quiz">
            <div className="pvz-quiz__meta">{isMulti ? '多选题' : '单选题'}</div>
            <p className="pvz-quiz__stem">{question.stem}</p>
            <div className="pvz-quiz__options">
              {question.options.map(option => (
                <button
                  key={option.key}
                  type="button"
                  className={`pvz-quiz__option ${selectedKeys.includes(option.key) ? 'is-selected' : ''}`}
                  onClick={() => toggleKey(option.key)}
                >
                  <span className="pvz-quiz__key">{option.key}</span>
                  {option.text}
                </button>
              ))}
            </div>
            <div className="pvz-quiz__actions">
              <Button theme="primary" block disabled={selectedKeys.length === 0 || submitting} onClick={submitAnswer}>
                提交答案
              </Button>
              <Button variant="text" block onClick={closeQuestion}>取消</Button>
            </div>
          </div>
        )}
      </Popup>

      {/* 结算弹层（右上角 ✕ 可关闭，HUD 🏁 可重新打开） */}
      <Popup visible={!!finish && !finishClosed} onClose={() => setFinishClosed(true)} placement="center">
        {finish && (
          <div className="pvz-finish">
            <button type="button" className="pvz-finish__close" onClick={() => setFinishClosed(true)} aria-label="关闭结算"><X size={18} /></button>
            <div className="pvz-finish__title">{sim.won ? '🎉 通关！草坪守住了！' : '🧟 草坪被攻陷了！'}</div>
            <p className="pvz-finish__sub">{sim.won ? `成功撑过全部 ${TOTAL_WAVES} 波进攻` : `坚持到第 ${sim.wave} 波，撑过 ${TOTAL_WAVES} 波即可通关`}</p>
            <div className="pvz-finish__score">{finish.score}<span>分</span></div>
            <div className="pvz-finish__stats">
              <span>☀️ 累计阳光 {finish.sun_total}</span>
              <span>🧟 击杀 {finish.zombies_killed}</span>
              <span>✅ 答对 {finish.correct_count}/{finish.total_count}</span>
              <span>🔥 最高连击 {finish.combo_max}</span>
            </div>
            <Button theme="primary" block onClick={restart}>再来一局</Button>
            <Button variant="outline" block onClick={() => { closeBoard(); openBoard(); }}>查看排行榜</Button>
          </div>
        )}
      </Popup>

      {/* 排行榜弹层 */}
      <Popup visible={boardOpen} onClose={closeBoard} placement="center">
        <div className="pvz-board">
          <div className="pvz-board__title">🏆 阳光保卫战排行榜</div>
          {board && board.items.length > 0 ? (
            <div className="pvz-board__list">
              {board.items.map(item => (
                <div key={item.rank} className={`pvz-board__row ${item.rank === board.my_rank ? 'is-me' : ''}`}>
                  <span className="pvz-board__rank">{item.rank}</span>
                  <span className="pvz-board__name">{item.name}</span>
                  <span className="pvz-board__score">{item.best_score}</span>
                </div>
              ))}
            </div>
          ) : (
            <p className="pvz-board__empty">{board ? '暂无战绩，等你来打头阵' : '加载中…'}</p>
          )}
        </div>
      </Popup>
    </div>
  );
}
