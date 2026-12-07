from main import project_name


def test_project_name_returns_package_name_placeholder() -> None:
    assert project_name() == "template-py"
