import sys


def project_name() -> str:
    return "template-py"


def main() -> None:
    sys.stdout.write(project_name() + "\n")


if __name__ == "__main__":
    main()
