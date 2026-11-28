"""A season's announced line-up, for forecasts before its first race.

Before a season's first result, the pre-quali forecast has no way to know who
drives for whom except last season's final race. That gets every team change
wrong and leaves rookies out. Teams announce their drivers months ahead, so
``app/entry_lists.json`` holds the line-up by season:

    {"2027": {"Driver Name": "Team Name", ...}}

Names must be spelled as ingestion spells them (the results feed), and teams as
the team is called that season. Fill it in once the line-up is announced, and
check it with ``scripts/dry_run_new_season.py --entry-list``. Once the season
has a result, or a grid is known, the file is not read for that season.
"""

import json
import logging
import os
from typing import Dict, Optional

logger = logging.getLogger(__name__)

PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "entry_lists.json")


def load(season: int, path: str = PATH) -> Optional[Dict[str, str]]:
    """The line-up for ``season``, or None when none has been written."""
    try:
        with open(path) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("entry list file unreadable (%s); using last season's line-up", exc)
        return None
    line_up = data.get(str(season))
    if not isinstance(line_up, dict) or not line_up:
        return None
    return {str(driver): str(team) for driver, team in line_up.items() if driver}
