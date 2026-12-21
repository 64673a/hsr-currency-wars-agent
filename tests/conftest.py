import pytest


@pytest.fixture(autouse=True)
def _isolated_guide_pool(tmp_path_factory, monkeypatch):
    """测试不读仓库里的攻略池(knowledge/guides.yaml)和本机勾选:默认是空的,要用的测试自己建 GuidePool。"""
    from cwagent import paths

    folder = tmp_path_factory.mktemp("guide-pool")
    monkeypatch.setattr(paths, "guide_pool_file", lambda: folder / "guides.yaml")
    monkeypatch.setattr(paths, "guide_local_file", lambda: folder / "guides.local.yaml")


@pytest.fixture(autouse=True)
def _no_auto_shop_wait(monkeypatch):
    """模拟的游戏不会在备战回合开头自动展开商店:默认不等它(否则每个进备战的测试多等几秒),要测这段等待的测试自己设。"""
    from cwagent.orchestrator import loop

    monkeypatch.setattr(loop, "SHOP_AUTO_WAIT", 0.0)
    monkeypatch.setattr(loop, "SHOP_AFTER_BANNER", 0.0)
