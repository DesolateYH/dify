import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import CroniterBadCronError, croniter

_DAY_OF_WEEK_LAST_TOKEN_PATTERN = re.compile(r"^([0-7]|[A-Za-z]{3})L$")
_WEEKDAY_ABBREVIATIONS = {
    "SUN": 0,
    "MON": 1,
    "TUE": 2,
    "WED": 3,
    "THU": 4,
    "FRI": 5,
    "SAT": 6,
}
_DAY_OF_MONTH_FIELD_INDEX = 2


def _has_last_weekday_day_of_week_syntax(day_of_week: str) -> bool:
    """
    Return whether the day-of-week field uses the documented `L` / `<weekday>L` forms.

    Preconditions:
        day_of_week is the fifth field of a 5-field cron expression.

    Postconditions:
        Returns True when any comma-separated token ends with an uppercase `L`.
    """
    return any(token.endswith("L") for token in day_of_week.split(","))


def _parse_last_weekday_day_of_week(cron_expression: str, day_of_week: str) -> tuple[list[str], set[int]]:
    """
    Split a day-of-week field into croniter tokens and last-occurrence weekdays.

    Preconditions:
        day_of_week contains at least one `L` or `<weekday>L` token.

    Postconditions:
        The returned regular tokens can be passed to croniter as a day-of-week
        field, and the returned weekday numbers are unique values in 0-6 where
        0 is Sunday. Malformed last-weekday tokens raise CroniterBadCronError.
    """
    regular_tokens: list[str] = []
    last_weekdays: set[int] = set()
    for token in day_of_week.split(","):
        if not token:
            raise CroniterBadCronError(f"[{cron_expression}] is not acceptable day-of-week field")
        if token == "L":
            # Documentation defines standalone `L` in day-of-week as Sunday.
            regular_tokens.append("0")
        elif not token.endswith("L"):
            regular_tokens.append(token)
        else:
            match = _DAY_OF_WEEK_LAST_TOKEN_PATTERN.match(token)
            if match is None:
                raise CroniterBadCronError(
                    f"[{cron_expression}] is not acceptable, invalid day-of-week last-occurrence token: '{token}'"
                )
            weekday_token = match.group(1)
            if weekday_token.isdigit():
                last_weekdays.add(int(weekday_token) % 7)
            else:
                weekday = _WEEKDAY_ABBREVIATIONS.get(weekday_token.upper())
                if weekday is None:
                    raise CroniterBadCronError(
                        f"[{cron_expression}] is not acceptable, invalid day-of-week last-occurrence token: '{token}'"
                    )
                last_weekdays.add(weekday)
    return regular_tokens, last_weekdays


def _calculate_next_run_at_with_last_weekday(
    cron_expression: str,
    minute: str,
    hour: str,
    day_of_month: str,
    month: str,
    day_of_week: str,
    tz: ZoneInfo,
    base_time: datetime,
) -> datetime:
    """
    Calculate the next UTC run time for an expression using day-of-week `L` syntax.

    Preconditions:
        cron_expression has exactly five fields and day_of_week uses at least one
        `L` or `<weekday>L` token.

    Postconditions:
        Returns the earliest UTC run strictly after base_time. Matches follow
        cron's OR rule when both day-of-month and day-of-week are restricted.
        Invalid fields raise croniter errors.
    """
    base_time_tz = base_time.astimezone(tz)
    regular_tokens, last_weekdays = _parse_last_weekday_day_of_week(cron_expression, day_of_week)

    # Validate minute/hour/day-of-month/month and detect whether day-of-month
    # restricts matches. Croniter follows cron's OR rule between the day fields
    # for regular weekday values, but combines them with AND for nth weekdays,
    # so nth weekdays are evaluated separately below.
    day_of_month_expression = f"{minute} {hour} {day_of_month} {month} *"
    expanded_fields, _ = croniter.expand(day_of_month_expression)
    candidates: list[str] = []
    if expanded_fields[_DAY_OF_MONTH_FIELD_INDEX] != ["*"]:
        candidates.append(day_of_month_expression)
    if regular_tokens:
        candidates.append(f"{minute} {hour} {day_of_month} {month} {','.join(regular_tokens)}")
    if last_weekdays:
        last_weekday_field = ",".join(f"L{weekday}" for weekday in sorted(last_weekdays))
        candidates.append(f"{minute} {hour} * {month} {last_weekday_field}")

    next_runs = [croniter(candidate, base_time_tz).get_next(datetime).astimezone(UTC) for candidate in candidates]
    return min(next_runs)


def calculate_next_run_at(
    cron_expression: str,
    timezone: str,
    base_time: datetime | None = None,
) -> datetime:
    """
    Calculate the next run time for a cron expression in a specific timezone.

    Args:
        cron_expression: Standard 5-field cron expression or predefined expression
        timezone: Timezone string (e.g., 'UTC', 'America/New_York')
        base_time: Base time to calculate from (defaults to current UTC time)

    Returns:
        Next run time in UTC

    Preconditions:
        cron_expression is a 5-field expression or an `@` macro, timezone is an
        IANA timezone name, and base_time is timezone-aware or None.

    Postconditions:
        Returns the earliest run strictly after base_time as a UTC datetime.
        Invalid expressions or timezones raise ValueError or a croniter error.

    Note:
        Supports enhanced cron syntax including:
        - Month abbreviations: JAN, FEB, MAR-JUN, JAN,JUN,DEC
        - Day abbreviations: MON, TUE, MON-FRI, SUN,WED,FRI
        - Predefined expressions: @daily, @weekly, @monthly, @yearly, @hourly
        - Special characters: ? wildcard, L (last day of month), `<weekday>L` /
          `<weekday abbreviation>L` (last occurrence of that weekday in the month),
          standalone `L` in day-of-week (Sunday), Sunday as 7
        - Standard 5-field format only (minute hour day month dayOfWeek)
    """
    # Validate cron expression format to match frontend behavior
    parts = cron_expression.strip().split()

    # Support both 5-field format and predefined expressions (matching frontend)
    if len(parts) != 5 and not cron_expression.startswith("@"):
        raise ValueError(
            f"Cron expression must have exactly 5 fields or be a predefined expression "
            f"(@daily, @weekly, etc.). Got {len(parts)} fields: '{cron_expression}'"
        )

    try:
        tz = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"Invalid timezone: {timezone!r}") from None

    if base_time is None:
        base_time = datetime.now(UTC)

    if len(parts) == 5 and _has_last_weekday_day_of_week_syntax(parts[4]):
        minute, hour, day_of_month, month, day_of_week = parts
        return _calculate_next_run_at_with_last_weekday(
            cron_expression,
            minute,
            hour,
            day_of_month,
            month,
            day_of_week,
            tz,
            base_time,
        )

    base_time_tz = base_time.astimezone(tz)
    cron = croniter(cron_expression, base_time_tz)
    next_run_tz = cron.get_next(datetime)
    next_run_utc = next_run_tz.astimezone(UTC)

    return next_run_utc


def convert_12h_to_24h(time_str: str) -> tuple[int, int]:
    """
    Parse 12-hour time format to 24-hour format for cron compatibility.

    Args:
        time_str: Time string in format "HH:MM AM/PM" (e.g., "12:30 PM")

    Returns:
        Tuple of (hour, minute) in 24-hour format

    Raises:
        ValueError: If time string format is invalid or values are out of range

    Examples:
        - "12:00 AM" -> (0, 0)    # Midnight
        - "12:00 PM" -> (12, 0)   # Noon
        - "1:30 PM"  -> (13, 30)
        - "11:59 PM" -> (23, 59)
    """
    if not time_str or not time_str.strip():
        raise ValueError("Time string cannot be empty")

    parts = time_str.strip().split()
    if len(parts) != 2:
        raise ValueError(f"Invalid time format: '{time_str}'. Expected 'HH:MM AM/PM'")

    time_part, period = parts
    period = period.upper()

    if period not in ["AM", "PM"]:
        raise ValueError(f"Invalid period: '{period}'. Must be 'AM' or 'PM'")

    time_parts = time_part.split(":")
    if len(time_parts) != 2:
        raise ValueError(f"Invalid time format: '{time_part}'. Expected 'HH:MM'")

    try:
        hour = int(time_parts[0])
        minute = int(time_parts[1])
    except ValueError as e:
        raise ValueError(f"Invalid time values: {e}") from e

    if hour < 1 or hour > 12:
        raise ValueError(f"Invalid hour: {hour}. Must be between 1 and 12")

    if minute < 0 or minute > 59:
        raise ValueError(f"Invalid minute: {minute}. Must be between 0 and 59")

    # Handle 12-hour to 24-hour edge cases
    if period == "PM" and hour != 12:
        hour += 12
    elif period == "AM" and hour == 12:
        hour = 0

    return hour, minute
