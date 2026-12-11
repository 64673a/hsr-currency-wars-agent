import pytest


@pytest.fixture(autouse=True)
def _isolated_guide_pool(tmp_path_factory, monkeypatch):
    """测试不读仓库里的攻略池(knowledge/guides.yaml)和本机勾选:默认是空的,要用的测试自己建 GuidePool。"""
    from cwagent import paths

    folder = tmp_path_factory.mktemp("guide-pool")
    monkeypatch.setattr(paths, "guide_pool_file", lambda: folder / "guides.yaml")
    monkeypatch.setattr(paths, "guide_local_file", lambda: folder / "guides.local.yaml")
