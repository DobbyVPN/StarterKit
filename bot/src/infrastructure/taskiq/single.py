"""One consumer per container. Docker supervises the process instead of Taskiq's pool."""

from taskiq.cli.worker.args import WorkerArgs
from taskiq.cli.worker.run import start_listen


def main() -> None:
    args = WorkerArgs.from_cli(
        [
            "src.infrastructure.taskiq.worker:worker",
            "--workers",
            "1",
            "--ack-type",
            "when_received",
            "--tasks-pattern",
            "src/infrastructure/taskiq/tasks/*.py",
            "--fs-discover",
        ]
    )
    start_listen(args)


if __name__ == "__main__":
    main()
