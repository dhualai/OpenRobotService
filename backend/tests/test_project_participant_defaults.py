"""项目工单默认相关参与人（张会丽）测试。"""
from app.modules.tasks.participant_defaults import (
    DEFAULT_PROJECT_PARTICIPANTS,
    EXCLUDED_PROJECT_IDS,
    project_default_participants,
)
from ai.core.task_adapter import _sync_task_participants
from app.models.task import TaskParticipant


class _Query:
    def filter(self, *args, **kwargs):
        return self

    def first(self):
        return None


class _FakeDb:
    def __init__(self):
        self.added = []

    def query(self, *args, **kwargs):
        return _Query()

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        pass

    def rollback(self):
        pass


def test_project_default_participants_only_for_project_tickets():
    assert project_default_participants("13", "江苏常州多摩川混场项目") == list(DEFAULT_PROJECT_PARTICIPANTS)
    assert project_default_participants("", "") == []
    assert project_default_participants("Leo_test", "摇人吧服务号") == []
    assert project_default_participants("000", "USP产品") == []
    assert project_default_participants("13", "摇人吧服务号提单") == []
    assert project_default_participants("13", "测试项目", "FEATURE", "某功能需求") == []
    assert project_default_participants("13", "测试项目", "feature", "某功能需求") == []
    assert project_default_participants("13", "测试项目", "SUPPORT", "项目评估") == []
    assert project_default_participants("13", "测试项目", "SUPPORT", "补项目评审") == []
    assert project_default_participants("13", "测试项目", "SUPPORT", "项目问题及进展跟进") == []
    assert project_default_participants("13", "测试项目", "SUPPORT", "【申请加入项目】某某项目") == []
    assert project_default_participants("13", "测试项目", "PROBLEM", "车辆故障停车界面无报错提示") == list(DEFAULT_PROJECT_PARTICIPANTS)
    assert project_default_participants("13", "测试项目", "BUG", "点击编辑按钮无响应") == list(DEFAULT_PROJECT_PARTICIPANTS)
    assert project_default_participants("13", "测试项目", "FIX", "基线缺陷") == list(DEFAULT_PROJECT_PARTICIPANTS)
    # 需求/版本/支持/其他都不是她需要的问题类工单（即使标题正常也排除）
    for non_problem in ("FEATURE", "REQUIREMENT", "RELEASE", "SUPPORT", "OTHER",
                        "feature", "support", "other"):
        assert project_default_participants("13", "测试项目", non_problem, "正常的问题标题") == []
    assert "Leo_test" in EXCLUDED_PROJECT_IDS and "000" in EXCLUDED_PROJECT_IDS


def test_sync_task_participants_adds_default_for_project_ticket():
    db = _FakeDb()
    _sync_task_participants(db, 101, [], project_id="13", project_name="测试项目")
    assert [p.username for p in db.added if isinstance(p, TaskParticipant)] == list(DEFAULT_PROJECT_PARTICIPANTS)


def test_sync_task_participants_skips_excluded_projects():
    db = _FakeDb()
    _sync_task_participants(db, 102, [], project_id="Leo_test", project_name="摇人吧服务号")
    assert not [p for p in db.added if isinstance(p, TaskParticipant)]


def test_sync_task_participants_skips_feature_and_project_evaluation():
    db = _FakeDb()
    _sync_task_participants(db, 104, [], project_id="13", project_name="测试项目", task_type="feature", title="某功能需求")
    _sync_task_participants(db, 105, [], project_id="13", project_name="测试项目", task_type="support", title="项目评估")
    _sync_task_participants(db, 106, [], project_id="13", project_name="测试项目", task_type="support", title="电梯跨楼层配置流程咨询")
    _sync_task_participants(db, 107, [], project_id="13", project_name="测试项目", task_type="other", title="为张俊磊1号派单")
    assert not [p for p in db.added if isinstance(p, TaskParticipant)]


def test_sync_task_participants_merges_explicit_and_default():
    db = _FakeDb()
    _sync_task_participants(db, 103, ["alice"], project_id="13", project_name="测试项目")
    usernames = [p.username for p in db.added if isinstance(p, TaskParticipant)]
    assert "alice" in usernames
    for username in DEFAULT_PROJECT_PARTICIPANTS:
        assert username in usernames
