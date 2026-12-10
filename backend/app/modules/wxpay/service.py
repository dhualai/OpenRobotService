"""微信支付业务编排：奖励记账 + 提现三分支决策 + 回调落库。

三分支决策（方案 4.3 / 8.4.1）是防重复出资的核心，务必保持「先查单再决策」：

    A. 已有 WAIT_USER_CONFIRM 且 package 未过期  -> 复用 package_info（不建新单）
    B. 已有其它非终态单                          -> 先查单刷新，再按刷新结果分流
    C. 无单 / 已到终态                          -> 用【新的 out_bill_no】发起转账

🔴 同一笔奖励上同时存在两笔非终态转账单 = 重复出资。
   并发由 reward_record 行锁（SELECT ... FOR UPDATE）串行化。
"""

import json
import secrets
import string
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.wxpay.client import WxpayServiceError, wxpay_client
from app.modules.wxpay.models import (
    RewardConfig,
    RewardRecord,
    RewardStatus,
    TransferBill,
    TransferBillState,
    WxpayNotifyLog,
    derive_reward_status,
)
from app.modules.wxpay.schemas import (
    GrantRewardIn,
    RewardOut,
    RewardStatsOut,
    TransferNotifyIn,
    WithdrawOut,
)
from app.services.logging import get_logger

logger = get_logger(__name__)

# package_info 有效期（官方：24 小时未确认自动关单退款）
PACKAGE_TTL = timedelta(hours=24)
# 转账单查询有效期（官方：仅支持 30 天内）
BILL_QUERY_WINDOW = timedelta(days=30)
# 微信硬性要求：单笔 >= 2000 元必须传收款人姓名做实名校验（Go 侧会先 RSA-OAEP 加密再提交）
USER_NAME_REQUIRED_FEN = 200000
# transfer_remark 上限（微信限制 32 字符；Go 侧按字符数校验，这里同步按字符截断）
MAX_REMARK_LEN = 32

_ALNUM = string.ascii_uppercase + string.digits


def gen_out_bill_no() -> str:
    """生成商户单号：只能数字+大小写字母，≤32 字符，每次新建必须全新。"""
    ts = datetime.utcnow().strftime("%Y%m%d%H%M%S")
    rand = "".join(secrets.choice(_ALNUM) for _ in range(6))
    return f"RP{ts}{rand}"[:32]


def _now() -> datetime:
    """UTC 当前时间（DB 会话时区已强制为 UTC，见 app/core/db.py）。"""
    return datetime.utcnow()


class RewardService:
    """奖励记录：发放与查询。发放时**不创建转账单**。"""

    @staticmethod
    async def grant(
        db: AsyncSession,
        payload: GrantRewardIn,
        role: Optional[str] = None,
        status: str = RewardStatus.PENDING_AUDIT,
        auto_commit: bool = True,
    ) -> Tuple[RewardRecord, bool]:
        """发放奖励（纯记账）。返回 (记录, 是否重复发放)。

        role / status 由调用方显式传入：
        - 手动测试（admin 转账测试）：role="manual", status=PENDING, auto_commit=True（原行为）
        - 业务自动发放：role=具体角色, status 由审核决策引擎决定
        """
        if payload.source_id:
            existed = (
                await db.execute(
                    select(RewardRecord).where(
                        RewardRecord.source_type == payload.source_type,
                        RewardRecord.source_id == payload.source_id,
                        # role 参与查重，但历史数据 role 可能为 NULL
                        (RewardRecord.role == role) | (RewardRecord.role.is_(None)),
                    )
                )
            ).scalar_one_or_none()
            if existed:
                return existed, True

        openid = payload.openid or payload.user_id  # user_id 本身就是微信 openid，无需额外查询

        days = payload.expire_days or int(settings.WXPAY_REWARD_EXPIRE_DAYS or 30)
        record = RewardRecord(
            id=uuid.uuid4().hex,
            user_id=payload.user_id,
            openid=openid or "",
            amount=int(payload.amount),
            scene_name=payload.scene_name,
            reward_desc=payload.reward_desc,
            remark=(payload.remark or "")[:32],
            source_type=payload.source_type or "",
            source_id=payload.source_id,
            role=role or "manual",
            status=status,
            expire_at=_now() + timedelta(days=days),
        )
        db.add(record)
        try:
            await db.flush()
            if auto_commit:
                await db.commit()
        except IntegrityError:
            await db.rollback()
            existed = (
                await db.execute(
                    select(RewardRecord).where(
                        RewardRecord.source_type == payload.source_type,
                        RewardRecord.source_id == payload.source_id,
                        (RewardRecord.role == role) | (RewardRecord.role.is_(None)),
                    )
                )
            ).scalar_one_or_none()
            if existed:
                return existed, True
            raise
        if auto_commit:
            await db.refresh(record)
        return record, False

    @staticmethod
    async def resolve_config(
        db: AsyncSession, key: str
    ) -> Optional[dict]:
        """读取 RewardConfig。不存在或 enabled=false 返回 None，调用方据此跳过业务。"""
        row = (
            await db.execute(
                select(RewardConfig).where(RewardConfig.config_key == key)
            )
        ).scalar_one_or_none()
        if row is None or not row.enabled:
            return None
        # config 列是 Text，手动 loads（ORM 层已从 JSON 改为 Text，避开 asyncmy 的 escape_dict bug）
        raw = row.config or "{}"
        try:
            return json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            return {}

    @staticmethod
    async def grant_batch(
        db: AsyncSession,
        items: List[GrantRewardIn],
        role: str,
        audit_policy: Optional[dict] = None,
        auto_commit: bool = True,
    ) -> Tuple[int, List[RewardRecord]]:
        """批量记账 + 审核决策。**只记账，不调微信转账**（规范 §5.2）。

        返回 (新建条数, 所有 RewardRecord 列表)。
        - 逐条查重 (source_type, source_id, role)；已存在则跳过
        - 新建后立即调 AuditDecisionEngine.evaluate() 分流：
          自动通过 → status=pending + audit_by='AUTO' + audit_at
          强制审核 → status=pending_audit + audit_remark 写风控原因
        - flush + commit 即可，status=pending 的奖励由 wxpay 定时任务
          `_flush_pending_rewards_to_withdraw` 统一扫出来发起 withdraw（事务外）
        """
        now = _now()
        created: List[RewardRecord] = []

        for payload in items:
            if not payload.source_id:
                logger.warning(
                    f"[reward] grant_batch 跳过无 source_id 的条目: user_id={payload.user_id}"
                )
                continue

            existed = (
                await db.execute(
                    select(RewardRecord).where(
                        RewardRecord.source_type == payload.source_type,
                        RewardRecord.source_id == payload.source_id,
                        (RewardRecord.role == role) | (RewardRecord.role.is_(None)),
                    )
                )
            ).scalar_one_or_none()
            if existed:
                continue

            openid = payload.openid or payload.user_id  # user_id 本身就是微信 openid

            reason = None
            if audit_policy:
                auto_pass = await AuditDecisionEngine.evaluate(
                    db, payload.user_id, payload.amount, audit_policy
                )
                if auto_pass:
                    status = RewardStatus.PENDING
                    audit_by = "AUTO"
                    audit_at = now
                    audit_remark = None
                else:
                    status = RewardStatus.PENDING_AUDIT
                    audit_by = None
                    audit_at = None
                    reason = await AuditDecisionEngine.reason(
                        db, payload.user_id, payload.amount, audit_policy
                    )
                    audit_remark = reason
            else:
                status = RewardStatus.PENDING_AUDIT
                audit_by = None
                audit_at = None
                audit_remark = None

            days = payload.expire_days or int(settings.WXPAY_REWARD_EXPIRE_DAYS or 30)
            record = RewardRecord(
                id=uuid.uuid4().hex,
                user_id=payload.user_id,
                openid=openid or "",
                amount=int(payload.amount),
                scene_name=payload.scene_name,
                reward_desc=payload.reward_desc,
                remark=(payload.remark or "")[:32],
                source_type=payload.source_type or "",
                source_id=payload.source_id,
                role=role,
                status=status,
                expire_at=now + timedelta(days=days),
                audit_by=audit_by,
                audit_at=audit_at,
                audit_remark=audit_remark,
            )
            db.add(record)
            created.append(record)

        if not created:
            return 0, []

        await db.flush()
        if auto_commit:
            await db.commit()

        return len(created), created

    @staticmethod
    async def get(db: AsyncSession, reward_id: str, user_id: str) -> Optional[RewardRecord]:
        return (
            await db.execute(
                select(RewardRecord).where(
                    RewardRecord.id == reward_id, RewardRecord.user_id == user_id
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def list_rewards(
        db: AsyncSession, user_id: str, status: Optional[str], page: int, size: int
    ) -> Tuple[List[RewardRecord], int]:
        conds = [RewardRecord.user_id == user_id]
        if status:
            values = [s.strip() for s in status.split(",") if s.strip()]
            if len(values) == 1:
                conds.append(RewardRecord.status == values[0])
            elif len(values) > 1:
                conds.append(RewardRecord.status.in_(values))

        total = (
            await db.execute(select(func.count(RewardRecord.id)).where(*conds))
        ).scalar() or 0

        rows = (
            await db.execute(
                select(RewardRecord)
                .where(*conds)
                .order_by(RewardRecord.created_at.desc())
                .offset((page - 1) * size)
                .limit(size)
            )
        ).scalars().all()
        return list(rows), int(total)

    @staticmethod
    async def stats(db: AsyncSession, user_id: str) -> RewardStatsOut:
        pending_amt = case(
            (RewardRecord.status == RewardStatus.PENDING, RewardRecord.amount), else_=0
        )
        pending_cnt = case((RewardRecord.status == RewardStatus.PENDING, 1), else_=0)
        success_amt = case(
            (RewardRecord.status == RewardStatus.SUCCESS, RewardRecord.amount), else_=0
        )
        withdrawing_amt = case(
            (RewardRecord.status == RewardStatus.WITHDRAWING, RewardRecord.amount), else_=0
        )
        withdrawing_cnt = case((RewardRecord.status == RewardStatus.WITHDRAWING, 1), else_=0)
        row = (
            await db.execute(
                select(
                    func.coalesce(func.sum(pending_amt), 0),
                    func.coalesce(func.sum(pending_cnt), 0),
                    func.coalesce(func.sum(success_amt), 0),
                    func.coalesce(func.sum(withdrawing_amt), 0),
                    func.coalesce(func.sum(withdrawing_cnt), 0),
                ).where(RewardRecord.user_id == user_id)
            )
        ).one()
        return RewardStatsOut(
            pending_amount=int(row[0] or 0),
            pending_count=int(row[1] or 0),
            withdrawn_amount=int(row[2] or 0),
            withdrawing_amount=int(row[3] or 0),
            withdrawing_count=int(row[4] or 0),
        )

    @staticmethod
    async def to_out(db: AsyncSession, reward: RewardRecord) -> RewardOut:
        """附带当前有效转账单状态（供前端决定按钮文案）。"""
        bill = await WithdrawService.latest_open_bill(db, reward.id)
        return RewardOut(
            id=reward.id,
            amount=reward.amount,
            scene_name=reward.scene_name,
            reward_desc=reward.reward_desc,
            status=reward.status,
            expire_at=reward.expire_at,
            withdrawn_at=reward.withdrawn_at,
            created_at=reward.created_at,
            bill_state=bill.state if bill else None,
            out_bill_no=bill.out_bill_no if bill else None,
        )


class WithdrawService:
    """立即提现 / 去确认（三分支决策）。"""

    @staticmethod
    async def latest_open_bill(
        db: AsyncSession, reward_id: str
    ) -> Optional[TransferBill]:
        """取该奖励最新一笔非终态转账单；无则返回 None。"""
        return (
            await db.execute(
                select(TransferBill)
                .where(
                    TransferBill.reward_id == reward_id,
                    TransferBill.is_terminal.is_(False),
                )
                .order_by(TransferBill.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def withdraw(
        db: AsyncSession,
        reward_id: str,
        user_id: str,
        provided_name: str = "",
        auto_commit: bool = True,
    ) -> WithdrawOut:
        """立即提现 / 去确认。

        provided_name：用户在前端 `need_real_name` 弹窗中填写的真实姓名。
        auto_commit：False 时不提交事务（供 grant_batch 同事务场景使用）。
        """
        if not getattr(settings, "WXPAY_ENABLED", False):
            return WithdrawOut(action="rejected", message="微信支付功能未启用")

        # 行锁：同一 reward 的并发提现串行化，保证「至多一笔非终态转账单」
        reward = (
            await db.execute(
                select(RewardRecord)
                .where(
                    RewardRecord.id == reward_id, RewardRecord.user_id == user_id
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if reward is None:
            return WithdrawOut(action="rejected", message="奖励不存在")

        now = _now()

        # 前置校验：审核未通过的奖励一律不可提现
        if reward.status in RewardStatus.NON_WITHDRAWABLE:
            if reward.status == RewardStatus.PENDING_AUDIT:
                return WithdrawOut(
                    action="rejected", message="奖励尚未通过财务审核，暂不可提现"
                )
            return WithdrawOut(action="rejected", message="奖励已被驳回")

        if reward.status == RewardStatus.SUCCESS:
            return WithdrawOut(action="success", message="已到账")
        if reward.status == RewardStatus.EXPIRED:
            return WithdrawOut(action="expired", message="奖励已失效")

        # 过期判定与回写
        if reward.expire_at and reward.expire_at < now:
            reward.status = RewardStatus.EXPIRED
            if auto_commit:
                await db.commit()
            return WithdrawOut(action="expired", message="奖励已失效")

        min_fen = int(getattr(settings, "WXPAY_MIN_WITHDRAW_FEN", 100) or 0)
        if reward.amount < min_fen:
            # 用 /100 + :g 而非 //100：整数除法在阈值非整百时会显示错误金额
            # （150 分 → "未满 1 元"，50 分 → "未满 0 元"）。
            return WithdrawOut(
                action="rejected",
                message=f"未满 {min_fen / 100:g} 元，暂不可提现",
            )
        max_fen = int(getattr(settings, "WXPAY_MAX_TRANSFER_FEN", 0) or 0)
        if max_fen and reward.amount > max_fen:
            return WithdrawOut(action="rejected", message="单笔金额超过上限，请联系客服")

        bill = await WithdrawService.latest_open_bill(db, reward.id)

        # 分支 B：非 WAIT_USER_CONFIRM 或 package 已过期 -> 先查单刷新
        if bill is not None:
            reusable = (
                TransferBillState.can_reuse_package(bill.state)
                and bill.package_expire_at is not None
                and bill.package_expire_at > now
            )
            if not reusable:
                bill = await WithdrawService._refresh_bill(db, bill, auto_commit=auto_commit)

        # 分支 A：复用 package_info
        if bill is not None and TransferBillState.can_reuse_package(bill.state):
            if bill.package_expire_at and bill.package_expire_at > now and bill.package_info:
                reward.status = RewardStatus.WITHDRAWING
                if auto_commit:
                    await db.commit()
                return WithdrawOut(
                    action="confirm",
                    message="请完成收款确认",
                    mch_id=str(getattr(settings, "WXPAY_MCH_ID", "") or ""),
                    app_id=str(settings.WXPAY_APP_ID_EFFECTIVE or ""),
                    package=bill.package_info,
                    out_bill_no=bill.out_bill_no,
                    state=bill.state or "",
                )

        # 分支 B 续：刷新后仍非终态
        if bill is not None and not TransferBillState.is_terminal(bill.state):
            reward.status = RewardStatus.WITHDRAWING
            if auto_commit:
                await db.commit()
            return WithdrawOut(
                action="processing",
                message="转账处理中，请稍后重试",
                out_bill_no=bill.out_bill_no,
                state=bill.state or "",
            )

        # 分支 C 前置：上一笔带姓名的转账单被微信判为 FAIL
        if reward.amount >= USER_NAME_REQUIRED_FEN and not (provided_name or "").strip():
            if await WithdrawService._last_bill_failed_with_name(db, reward.id):
                return WithdrawOut(
                    action="need_real_name",
                    message="收款人姓名与微信实名信息不一致，请填写真实姓名",
                )

        # 分支 C：无单或已终态 -> 用新的 out_bill_no 发起转账
        return await WithdrawService._create_bill(
            db, reward, provided_name, auto_commit=auto_commit
        )

    @staticmethod
    async def _refresh_bill(
        db: AsyncSession, bill: TransferBill, auto_commit: bool = True
    ) -> Optional[TransferBill]:
        """查单刷新转账单。"""
        try:
            data = await wxpay_client.query_transfer(bill.out_bill_no)
        except WxpayServiceError as e:
            if e.status_code == 404:
                logger.warning(
                    f"[wxpay] 转账单在微信侧不存在，删除占位: out_bill_no={bill.out_bill_no}"
                )
                await db.delete(bill)
                return None
            bill.last_query_at = _now()
            bill.query_count = (bill.query_count or 0) + 1
            if auto_commit:
                await db.commit()
            return bill

        state = data.get("state") or bill.state
        bill.state = state
        bill.transfer_bill_no = data.get("transfer_bill_no") or bill.transfer_bill_no
        bill.fail_reason = data.get("fail_reason") or ""
        bill.wx_update_time = data.get("update_time") or ""
        bill.is_terminal = TransferBillState.is_terminal(state)
        bill.last_query_at = _now()
        bill.query_count = (bill.query_count or 0) + 1
        if auto_commit:
            await db.commit()
        return bill

    @staticmethod
    async def _resolve_user_name(db: AsyncSession, user_id: str) -> Optional[str]:
        """取默认收款人姓名（微信 >= 2000 元转账的实名校验要求）。

        ⚠️ users.name 的初始值可能是微信昵称，首次大额提现大概率被微信拒绝 —— 这是**故意**的：
        拒绝后由 `need_real_name` 引导用户填写真实姓名，微信受理后回写 users.name，
        后续支付直接复用。用户若擅自改坏 users.name，下次提现同样会被检出并再次引导重填，
        形成自愈闭环。
        """
        from app.models.identity import UserDB

        row = (
            await db.execute(select(UserDB.name).where(UserDB.id == user_id))
        ).scalar_one_or_none()
        return (row or "").strip() or None

    @staticmethod
    async def _last_bill_failed_with_name(db: AsyncSession, reward_id: str) -> bool:
        """最近一笔终态转账单是否失败（即当前 users.name 已被微信证伪）。

        金额达到实名阈值时建单**必然**携带姓名，因此「最近一笔终态单 = FAIL」
        即可判定当前 `users.name` 没通过微信实名校验，下次必须让用户重新填写，
        而不是拿同一个名字反复试。
        """
        bill = (
            await db.execute(
                select(TransferBill)
                .where(
                    TransferBill.reward_id == reward_id,
                    TransferBill.is_terminal.is_(True),
                )
                .order_by(TransferBill.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return bill is not None and (bill.state or "").upper() == TransferBillState.FAIL

    @staticmethod
    async def _persist_user_name(db: AsyncSession, user_id: str, user_name: str) -> None:
        """把已被微信受理的收款人姓名固化到 users.name，供后续支付复用。

        ⚠️ 只在微信**受理**该姓名后调用（而非最终 SUCCESS），因此极少数情况下
        固化的姓名仍可能在异步校验中被判不符 —— 届时该单会 FAIL，
        下次提现由 _last_bill_failed_with_name 检出并再次引导用户重填，形成自愈闭环。

        不在此处 commit，由调用方统一提交。
        """
        from app.models.identity import UserDB

        user = (
            await db.execute(select(UserDB).where(UserDB.id == user_id))
        ).scalar_one_or_none()
        if user is None:
            return
        if (user.name or "").strip() != user_name:
            user.name = user_name
            logger.info(f"[wxpay] 收款人真实姓名已固化: user_id={user_id}")

    @staticmethod
    async def _create_bill(
        db: AsyncSession,
        reward: RewardRecord,
        provided_name: str = "",
        auto_commit: bool = True,
    ) -> WithdrawOut:
        """发起转账（必须先落占位单，保证回调到达时能定位到 reward）。"""
        if reward.source_type == "learning_review":
            from app.models.identity import UserDB
            from app.modules.wxpay.newcomer_bonus import resolve_openid

            user = await db.get(UserDB, reward.user_id)
            reward.openid = resolve_openid(user) if user else ""
        # 前置校验：reward.openid 为空 → 用户未绑微信，不能提现
        if not (reward.openid or "").strip():
            return WithdrawOut(
                action="rejected",
                message="请先绑定微信账户，再发起提现",
            )
        now = _now()

        user_name = ""
        if reward.amount >= USER_NAME_REQUIRED_FEN:
            user_name = (provided_name or "").strip()
            if not user_name:
                user_name = (
                    await WithdrawService._resolve_user_name(db, reward.user_id) or ""
                ).strip()
            if not user_name:
                logger.info(
                    f"[wxpay] 无可用收款人姓名，要求用户填写: reward_id={reward.id} "
                    f"amount={reward.amount}"
                )
                return WithdrawOut(
                    action="need_real_name",
                    message="单笔超过 2000 元需收款人真实姓名，请填写与微信实名一致的姓名",
                )

        out_bill_no = gen_out_bill_no()
        bill = TransferBill(
            id=uuid.uuid4().hex,
            reward_id=reward.id,
            out_bill_no=out_bill_no,
            appid=str(settings.WXPAY_APP_ID_EFFECTIVE or ""),
            mchid=str(getattr(settings, "WXPAY_MCH_ID", "") or ""),
            openid=reward.openid,
            amount=reward.amount,
            state="",
            is_terminal=False,
            package_expire_at=now + PACKAGE_TTL,
        )
        db.add(bill)
        await db.flush()

        try:
            data = await wxpay_client.create_transfer(
                out_bill_no=out_bill_no,
                openid=reward.openid,
                amount=reward.amount,
                remark=(reward.remark or reward.reward_desc or "")[:MAX_REMARK_LEN],
                user_name=user_name,
                scene_name=reward.scene_name,
                reward_desc=reward.reward_desc,
                perception=str(getattr(settings, "WXPAY_USER_RECV_PERCEPTION", "") or ""),
                scene_id=str(getattr(settings, "WXPAY_TRANSFER_SCENE_ID", "") or ""),
            )
        except WxpayServiceError as e:
            if (not e.system_error) and 400 <= e.status_code < 500:
                logger.warning(
                    f"[wxpay] 发起转账被拒绝，占位单已删除: "
                    f"out_bill_no={out_bill_no} code={e.code} msg={e}"
                )
                await db.delete(bill)
                reward.status = RewardStatus.PENDING
                if auto_commit:
                    await db.commit()
                if user_name:
                    logger.warning(
                        f"[wxpay] 携带姓名的转账被微信拒绝，疑似姓名不符: "
                        f"out_bill_no={out_bill_no} code={e.code}"
                    )
                    return WithdrawOut(
                        action="need_real_name",
                        message="收款人姓名与微信实名信息不一致，请填写真实姓名",
                    )
                # 微信原提示为"充值后可以原单号发起重试，请勿更换商户单号"，但本分支
                # 已在上面删除占位单，重试时会生成新的 out_bill_no，原单号实际已不存在；
                # 直接透传会让用户/运营以为要去记一串 RP... 单号，故换成可操作的提示。
                if e.code == "NOT_ENOUGH":
                    return WithdrawOut(
                        action="rejected",
                        message="运营账户余额不足，请通知运营方充值后重新发起提现",
                    )
                return WithdrawOut(action="rejected", message=e.message or "发起转账失败")
            logger.error(
                f"[wxpay] 发起转账异常，占位单保留待查单: "
                f"out_bill_no={out_bill_no} request_id={e.request_id} err={e}"
            )
            reward.status = RewardStatus.WITHDRAWING
            if auto_commit:
                await db.commit()
            return WithdrawOut(
                action="processing",
                message="转账处理中，请稍后重试",
                out_bill_no=out_bill_no,
            )

        state = data.get("state") or ""
        bill.state = state
        bill.transfer_bill_no = data.get("transfer_bill_no") or ""
        bill.package_info = data.get("package_info") or ""
        bill.wx_create_time = data.get("create_time") or ""
        bill.is_terminal = TransferBillState.is_terminal(state)

        reward.status = derive_reward_status(state)
        if reward.status == RewardStatus.SUCCESS:
            reward.withdrawn_at = now
        if user_name:
            await WithdrawService._persist_user_name(db, reward.user_id, user_name)
        if auto_commit:
            await db.commit()

        if bill.package_info:
            return WithdrawOut(
                action="confirm",
                message="请完成收款确认",
                mch_id=str(getattr(settings, "WXPAY_MCH_ID", "") or ""),
                app_id=str(settings.WXPAY_APP_ID_EFFECTIVE or ""),
                package=bill.package_info,
                out_bill_no=out_bill_no,
                state=state,
            )
        return WithdrawOut(
            action="processing",
            message="转账处理中，请稍后重试",
            out_bill_no=out_bill_no,
            state=state,
        )


class NotifyService:
    """接收 Go 服务推送的回调结果并落库（方案 8.4.2）。"""

    @staticmethod
    async def handle(db: AsyncSession, payload: TransferNotifyIn) -> Tuple[bool, str]:
        """处理转账回调。返回 (是否重复通知, 说明)。"""
        existed = (
            await db.execute(
                select(WxpayNotifyLog.id).where(
                    WxpayNotifyLog.notify_id == payload.notify_id
                )
            )
        ).scalar_one_or_none()
        if existed:
            return True, "duplicated"

        log = WxpayNotifyLog(
            id=uuid.uuid4().hex,
            notify_id=payload.notify_id,
            event_type=payload.event_type,
            resource_type="encrypt-resource",
            biz_no=payload.out_bill_no,
            decrypted=payload.model_dump(),
            process_result="DONE",
            processed_at=_now(),
        )
        db.add(log)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            return True, "duplicated"

        bill = (
            await db.execute(
                select(TransferBill).where(
                    TransferBill.out_bill_no == payload.out_bill_no
                )
            )
        ).scalar_one_or_none()

        if bill is None:
            # 正常流程中占位单先于建单落库，走到这里说明数据异常；
            # 必须返回 2xx 避免微信无限重试，同时留痕告警由巡检任务兜底。
            logger.error(
                f"[wxpay] 回调对应的转账单不存在: out_bill_no={payload.out_bill_no} "
                f"notify_id={payload.notify_id}"
            )
            await db.commit()
            return False, "bill_not_found"

        state = (payload.state or "").upper()
        if bill.is_terminal:
            # 终态不回退，防止乱序通知把 SUCCESS 打回
            logger.warning(
                f"[wxpay] 转账单已终态，忽略回调: out_bill_no={payload.out_bill_no} "
                f"current={bill.state} incoming={state}"
            )
            await db.commit()
            return False, "already_terminal"

        bill.state = state
        bill.is_terminal = TransferBillState.is_terminal(state)
        bill.fail_reason = payload.fail_reason or ""
        bill.transfer_bill_no = payload.transfer_bill_no or bill.transfer_bill_no
        bill.wx_update_time = payload.update_time or ""
        bill.last_query_at = _now()

        reward = (
            await db.execute(
                select(RewardRecord).where(RewardRecord.id == bill.reward_id)
            )
        ).scalar_one_or_none()
        if reward is not None:
            if state == TransferBillState.SUCCESS:
                reward.status = RewardStatus.SUCCESS
                reward.withdrawn_at = _now()
            elif bill.is_terminal:
                reward.status = RewardStatus.PENDING
            else:
                reward.status = RewardStatus.WITHDRAWING

        await db.commit()
        logger.info(
            f"[wxpay] 转账回调已处理: out_bill_no={payload.out_bill_no} "
            f"state={state} amount={payload.transfer_amount}"
        )
        return False, "done"


async def expire_overdue_rewards(db: AsyncSession) -> int:
    """超期未提现的奖励置为已失效。返回影响行数。"""
    rows = (
        await db.execute(
            select(RewardRecord).where(
                RewardRecord.status == RewardStatus.PENDING,
                RewardRecord.expire_at.isnot(None),
                RewardRecord.expire_at < _now(),
            )
        )
    ).scalars().all()
    for r in rows:
        r.status = RewardStatus.EXPIRED
    if rows:
        await db.commit()
    return len(rows)


async def reconcile_open_bills(db: AsyncSession, limit: int = 200) -> int:
    """兜底查单：刷新非终态转账单（微信不保证回调送达，这是必选项）。"""
    rows = (
        await db.execute(
            select(TransferBill)
            .where(
                TransferBill.is_terminal.is_(False),
                TransferBill.created_at >= _now() - BILL_QUERY_WINDOW,
            )
            .order_by(TransferBill.created_at.asc())
            .limit(limit)
        )
    ).scalars().all()

    refreshed = 0
    for bill in rows:
        try:
            data = await wxpay_client.query_transfer(bill.out_bill_no)
        except WxpayServiceError as e:
            if e.status_code == 404:
                # 微信侧无单：删除占位，奖励回退为待提现
                reward = (
                    await db.execute(
                        select(RewardRecord).where(RewardRecord.id == bill.reward_id)
                    )
                ).scalar_one_or_none()
                if reward is not None and reward.status == RewardStatus.WITHDRAWING:
                    reward.status = RewardStatus.PENDING
                await db.delete(bill)
                await db.commit()
                refreshed += 1
                continue
            logger.warning(f"[wxpay] 兜底查单失败: {bill.out_bill_no} err={e}")
            continue

        state = data.get("state") or bill.state
        bill.state = state
        bill.transfer_bill_no = data.get("transfer_bill_no") or bill.transfer_bill_no
        bill.fail_reason = data.get("fail_reason") or ""
        bill.wx_update_time = data.get("update_time") or ""
        bill.is_terminal = TransferBillState.is_terminal(state)
        bill.last_query_at = _now()
        bill.query_count = (bill.query_count or 0) + 1

        reward = (
            await db.execute(
                select(RewardRecord).where(RewardRecord.id == bill.reward_id)
            )
        ).scalar_one_or_none()
        if reward is not None:
            if state == TransferBillState.SUCCESS:
                reward.status = RewardStatus.SUCCESS
                reward.withdrawn_at = reward.withdrawn_at or _now()
            elif bill.is_terminal:
                if reward.status == RewardStatus.WITHDRAWING:
                    reward.status = RewardStatus.PENDING
            else:
                reward.status = RewardStatus.WITHDRAWING
        await db.commit()
        refreshed += 1
    return refreshed


async def check_consistency(db: AsyncSession) -> Dict[str, int]:
    """一致性巡检：奖励=提现中 但无「非终态」转账单 -> 回退为待提现。"""
    rows = (
        await db.execute(
            select(RewardRecord).where(RewardRecord.status == RewardStatus.WITHDRAWING)
        )
    ).scalars().all()

    fixed = 0
    stuck = 0
    for reward in rows:
        bill = await WithdrawService.latest_open_bill(db, reward.id)
        if bill is None:
            reward.status = RewardStatus.PENDING
            fixed += 1
        elif bill.created_at and bill.created_at < _now() - timedelta(hours=48):
            logger.warning(
                f"[wxpay] 转账单长时间未终态，需人工介入: "
                f"out_bill_no={bill.out_bill_no} state={bill.state}"
            )
            stuck += 1
    if rows:
        await db.commit()
    return {"withdrawing": len(rows), "fixed": fixed, "stuck": stuck}


class AuditDecisionEngine:
    """审核决策引擎：小额/低风险奖励自动通过，大额/高频用户强制财务审核。

    决策步骤（按短路顺序）：
    1. auto_pass_max_fen        — 单笔金额超阈值？→ 强制审核
    2. force_audit_user_total_count — 用户累计奖励次数超阈值？→ 强制审核
    3. force_audit_user_daily_fen — 用户当日奖励金额超阈值？→ 强制审核
    全部通过 → 自动通过
    """

    @staticmethod
    async def evaluate(
        db: AsyncSession, user_id: str, amount_fen: int, policy: dict
    ) -> bool:
        """返回 True=自动通过，False=强制审核。"""
        # 1. 金额阈值
        max_fen = int(policy.get("auto_pass_max_fen", 0) or 0)
        if max_fen and amount_fen > max_fen:
            return False

        # 2. 用户累计奖励次数
        force_total = int(policy.get("force_audit_user_total_count", 0) or 0)
        if force_total > 0:
            cnt = (
                await db.execute(
                    select(func.count(RewardRecord.id)).where(
                        RewardRecord.user_id == user_id
                    )
                )
            ).scalar() or 0
            if int(cnt) >= force_total:
                return False

        # 3. 用户当日奖励金额
        force_daily = int(policy.get("force_audit_user_daily_fen", 0) or 0)
        if force_daily > 0:
            today_start = _now().date()
            # func.DATE 在 MySQL / SQLite 下都正确渲染为 DATE(created_at)，
            # func.func("DATE", ...) 会被渲染成 helpdesk_724.DATE(...) 导致 MySQL 报 "FUNCTION ... does not exist"
            daily_sum = (
                await db.execute(
                    select(func.coalesce(func.sum(RewardRecord.amount), 0)).where(
                        RewardRecord.user_id == user_id,
                        func.DATE(RewardRecord.created_at) == str(today_start),
                    )
                )
            ).scalar() or 0
            if int(daily_sum) >= force_daily:
                return False

        return True

    @staticmethod
    async def reason(
        db: AsyncSession, user_id: str, amount_fen: int, policy: dict
    ) -> str:
        """返回触发强制审核的具体原因（用于 audit_remark 和前端风控标记）。"""
        reasons: List[str] = []

        max_fen = int(policy.get("auto_pass_max_fen", 0) or 0)
        if max_fen and amount_fen > max_fen:
            reasons.append(f"金额超 {max_fen // 100} 元自动通过阈值")

        force_total = int(policy.get("force_audit_user_total_count", 0) or 0)
        if force_total > 0:
            cnt = (
                await db.execute(
                    select(func.count(RewardRecord.id)).where(
                        RewardRecord.user_id == user_id
                    )
                )
            ).scalar() or 0
            if int(cnt) >= force_total:
                reasons.append(f"累计奖励 {int(cnt)} 次 ≥ {force_total} 次强制审核阈值")

        force_daily = int(policy.get("force_audit_user_daily_fen", 0) or 0)
        if force_daily > 0:
            today_start = _now().date()
            daily_sum = (
                await db.execute(
                    select(func.coalesce(func.sum(RewardRecord.amount), 0)).where(
                        RewardRecord.user_id == user_id,
                        func.DATE(RewardRecord.created_at) == str(today_start),
                    )
                )
            ).scalar() or 0
            if int(daily_sum) >= force_daily:
                reasons.append(f"当日奖励 {int(daily_sum) // 100} 元 ≥ {force_daily // 100} 元强制审核阈值")

        return "; ".join(reasons) if reasons else "风控规则触发"
