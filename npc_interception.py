"""Short-horizon NPC interception; prediction is for walking only."""
from farming import adjacent_path


def staging_path(grid, player, current, previous=None, elapsed_ms=None):
    direct = adjacent_path(grid, player, current)
    if not previous or not isinstance(elapsed_ms, (int, float)) or not 0 < elapsed_ms <= 2000:
        return direct
    dx, dy = current[0] - previous[0], current[1] - previous[1]
    if (not dx and not dy) or dx and dy or abs(dx) + abs(dy) > 3:
        return direct
    ahead = (current[0] + (1 if dx > 0 else -1 if dx < 0 else 0),
             current[1] + (1 if dy > 0 else -1 if dy < 0 else 0))
    if not grid.free(ahead):
        return direct
    predicted = adjacent_path(grid, player, ahead)
    # Never enter the NPC's current cell or an unverified predicted stand.
    if not predicted or current in predicted[1:] or not grid.free(predicted[-1]):
        return direct
    if direct and len(predicted) > len(direct) + 2:
        return direct
    return predicted
