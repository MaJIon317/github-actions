"""Progress counts successful required tasks, never elapsed time."""


def calculate(tasks):
    completed = sum(value == 'success' for _, value in tasks)
    total = len(tasks)
    percent = completed * 100 // total if total else 0
    blocks = completed * 20 // total if total else 0
    return '█' * blocks + '░' * (20 - blocks), percent, tasks
