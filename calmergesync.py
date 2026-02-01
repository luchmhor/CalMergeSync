#!/usr/bin/env python3
"""
Calendar merger script using CalDAV and iCalendar.

This script merges ICS calendar files into a WebDAV calendar by:
1. Downloading the main calendar from WebDAV
2. Determining the date range from the input ICS file
3. Deleting existing events in that date range
4. Adding all events from the input ICS file (with attendee info stripped by default)
5. Uploading the merged calendar back to WebDAV

By default, ATTENDEE and X-* properties are removed to import only core event data.
Use --keep-attendees to preserve attendee information and extended properties.

Configuration is read from a YAML config file (default: calendar_config.yml)

Requirements: pip install requests icalendar tyro pyyaml

Author: Calendar Merger Tool
Version: 3.0
"""

import os
from pathlib import Path
from icalendar import Calendar
from datetime import datetime, timedelta, date, timezone
import tyro
import requests
from requests.auth import HTTPBasicAuth
from typing import Annotated
import yaml

def load_config(config_path: Path) -> dict:
    """Load configuration from YAML file."""
    if not config_path.exists():
        raise FileNotFoundError(
            f"Config file not found: {config_path}\n"
            f"Create a YAML config file with:\n"
            f"  webdav_url: https://your-server.com/path/to/calendar.ics\n"
            f"  username: your_username\n"
            f"  password: your_password"
        )

    try:
        with open(config_path, 'r') as f:
            config = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise ValueError(f"Invalid YAML format in config file: {e}")

    if not config:
        raise ValueError("Config file is empty")

    # Required fields
    required_fields = ['webdav_url', 'username']
    missing_fields = [field for field in required_fields if field not in config]

    if missing_fields:
        raise ValueError(f"Config file missing required fields: {', '.join(missing_fields)}")

    # Build config dictionary
    cfg = {
        'webdav_url': config['webdav_url'],
        'username': config['username'],
        'password': config.get('password', ''),
        'calendar_name': config.get('calendar_name', None),
    }

    # Password fallback: config file -> environment variable
    password_source = None

    if cfg['password']:
        password_source = 'config file'
    else:
        env_password = os.getenv('CALDAV_PASSWORD', '')
        if env_password:
            cfg['password'] = env_password
            password_source = 'environment variable'

    if not cfg['password']:
        raise ValueError(
            "Password not found. Set it in config file or CALDAV_PASSWORD environment variable:\n"
            "  Config file: password: your_password\n"
            "  Environment: export CALDAV_PASSWORD='your_password'"
        )

    cfg['password_source'] = password_source
    return cfg

def download_calendar_ics(url: str, username: str, password: str) -> Calendar:
    """Download ICS file via WebDAV."""
    try:
        response = requests.get(
            url,
            auth=HTTPBasicAuth(username, password),
            timeout=30
        )
        response.raise_for_status()
        return Calendar.from_ical(response.content)
    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 401:
            raise RuntimeError("Authentication failed. Check USERNAME and PASSWORD.")
        elif e.response.status_code == 404:
            raise RuntimeError(f"Calendar not found at URL: {url}")
        else:
            raise RuntimeError(f"HTTP error downloading calendar: {e}")
    except requests.exceptions.ConnectionError:
        raise RuntimeError(f"Connection error. Check URL and network connection.")
    except requests.exceptions.Timeout:
        raise RuntimeError("Request timed out after 30 seconds.")
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"Failed to download calendar: {e}")
    except Exception as e:
        raise RuntimeError(f"Failed to parse calendar: {e}")

def upload_calendar_ics(url: str, username: str, password: str, cal: Calendar):
    """Upload ICS file via WebDAV PUT."""
    try:
        response = requests.put(
            url,
            auth=HTTPBasicAuth(username, password),
            data=cal.to_ical(),
            headers={'Content-Type': 'text/calendar; charset=utf-8'},
            timeout=30
        )
        response.raise_for_status()
        print(f"✓ Uploaded calendar to {url}")
    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 401:
            raise RuntimeError("Authentication failed during upload.")
        else:
            raise RuntimeError(f"HTTP error uploading calendar: {e}")
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"Failed to upload calendar: {e}")

def save_backup(cal: Calendar, backup_path: str = "calendar_backup.ics"):
    """Save backup of calendar."""
    try:
        Path(backup_path).write_bytes(cal.to_ical())
        print(f"✓ Backup saved to {backup_path}")
    except Exception as e:
        raise RuntimeError(f"Failed to save backup: {e}")

def print_calendar_info(cal: Calendar, label: str):
    """Print calendar name and metadata."""
    print(f"\n{label}:")
    if cal.get('X-WR-CALNAME'):
        print(f"  Calendar name (X-WR-CALNAME): {cal.get('X-WR-CALNAME')}")
    if cal.get('NAME'):
        print(f"  Calendar name (NAME): {cal.get('NAME')}")
    if cal.get('X-WR-CALDESC'):
        print(f"  Description: {cal.get('X-WR-CALDESC')}")

    event_count = len(list(cal.walk('VEVENT')))
    print(f"  Events: {event_count}")

def get_event_summary(component) -> str:
    """Extract a readable summary of an event."""
    summary = component.get('summary', 'No Title')
    uid = component.get('uid', 'No UID')

    start = component.get('dtstart')
    end = component.get('dtend')

    start_str = str(start.dt) if start else 'No start'
    end_str = str(end.dt) if end else 'No end'

    return f"{summary} | {start_str} → {end_str} | UID: {uid}"

def clean_event_properties(component, verbose_detail: bool = False):
    """Remove attendee and X-* properties from an event component.

    Removes:
    - ATTENDEE properties (all participants)
    - X-* properties (extended/custom properties)

    Preserves:
    - ORGANIZER property (event organizer)
    - All standard iCalendar properties
    """
    removed_properties = []

    # Get all property names in the component
    properties_to_check = list(component.keys())

    for prop in properties_to_check:
        # Remove ATTENDEE properties
        if prop == 'ATTENDEE':
            while 'ATTENDEE' in component:
                del component['ATTENDEE']
                removed_properties.append('ATTENDEE')
        # Remove X-* properties (custom/extended properties)
        elif prop.startswith('X-'):
            while prop in component:
                del component[prop]
                removed_properties.append(prop)

    if verbose_detail and removed_properties:
        unique_props = list(set(removed_properties))
        return component, unique_props

    return component, []

def strip_calendar_properties(cal: Calendar, verbose: bool = True) -> tuple[Calendar, int, int]:
    """Remove attendee and X-* properties from all events in calendar."""
    modified_count = 0
    total_attendees_removed = 0

    for component in cal.walk('VEVENT'):
        # Check if event has properties to remove
        has_attendees = 'ATTENDEE' in component
        has_x_properties = any(key.startswith('X-') for key in component.keys())

        if has_attendees or has_x_properties:
            component, removed = clean_event_properties(component, verbose_detail=True)
            modified_count += 1
            total_attendees_removed += removed.count('ATTENDEE')

    if verbose and modified_count > 0:
        print(f"  ✓ Cleaned {modified_count} events: removed {total_attendees_removed} attendees and X-* properties")

    return cal, modified_count, total_attendees_removed

def normalize_to_datetime(dt):
    """Convert date to datetime and make timezone-aware (UTC if naive)."""
    # Convert date to datetime
    if isinstance(dt, date) and not isinstance(dt, datetime):
        dt = datetime.combine(dt, datetime.min.time())

    # Make timezone-aware if naive
    if isinstance(dt, datetime) and dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    return dt

def delete_events_in_range(cal: Calendar, start_dt, end_dt, verbose: bool = True) -> Calendar:
    """Remove events from calendar that overlap with date range."""
    events_to_keep = []
    deleted_events = []
    deleted = 0

    # Normalize range boundaries
    start_dt = normalize_to_datetime(start_dt)
    end_dt = normalize_to_datetime(end_dt)

    for component in cal.walk('VEVENT'):
        event_start = component.get('dtstart').dt
        event_end = component.get('dtend').dt if component.get('dtend') else event_start

        # Normalize event dates
        event_start = normalize_to_datetime(event_start)
        event_end = normalize_to_datetime(event_end)

        # Check if event overlaps with range
        # Keep event if it ends before range starts OR starts after range ends
        if event_end < start_dt or event_start > end_dt:
            events_to_keep.append(component)
        else:
            deleted_events.append(component)
            deleted += 1

    # Remove all VEVENTs
    cal.subcomponents = [c for c in cal.subcomponents if c.name != 'VEVENT']

    # Add back events to keep
    for event in events_to_keep:
        cal.add_component(event)

    print(f"✓ Deleted {deleted} events in range [{start_dt.date()}, {end_dt.date()}]")

    # Print deleted events list if verbose
    if verbose and deleted_events:
        print(f"\n  📋 DELETED EVENTS ({len(deleted_events)}):")
        print("  " + "-" * 70)
        for i, event in enumerate(deleted_events, 1):
            print(f"  {i:2d}. {get_event_summary(event)}")
    elif verbose:
        print("\n  (No events were deleted)")

    return cal

def add_events(cal: Calendar, new_cal: Calendar, verbose: bool = True) -> Calendar:
    """Add all events from new_cal to cal."""
    added_events = []
    added = 0

    for component in new_cal.walk('VEVENT'):
        cal.add_component(component)
        added_events.append(component)
        added += 1

    print(f"✓ Added {added} events")

    # Print added events list if verbose
    if verbose and added_events:
        print(f"\n  📋 ADDED EVENTS ({len(added_events)}):")
        print("  " + "-" * 70)
        for i, event in enumerate(added_events, 1):
            print(f"  {i:2d}. {get_event_summary(event)}")

    return cal

def main(
    ics: Annotated[
        Path,
        tyro.conf.Positional,
        tyro.conf.arg(
            help="Path to the ICS file to merge. Must contain at least one VEVENT."
        )
    ],
    config: Annotated[
        Path,
        tyro.conf.arg(
            help="Path to configuration file (YAML format)."
        )
    ] = Path("calendar_config.yml"),
    backup: Annotated[
        bool,
        tyro.conf.arg(
            help="Create backup before uploading. Use --no-backup to disable."
        )
    ] = True,
    dry_run: Annotated[
        bool,
        tyro.conf.arg(
            help="Preview mode - show what would happen without uploading to WebDAV."
        )
    ] = False,
    backup_path: Annotated[
        str,
        tyro.conf.arg(
            help="Path where backup file should be saved (only used if backup=True)."
        )
    ] = "calendar_backup.ics",
    verbose: Annotated[
        bool,
        tyro.conf.arg(
            help="Print detailed lists of deleted and added events (debug mode)."
        )
    ] = True,
    keep_attendees: Annotated[
        bool,
        tyro.conf.arg(
            help="Keep attendee information and X-* properties (by default they are removed)."
        )
    ] = False,
):
    """Calendar Merger - Merge ICS files into WebDAV CalDAV calendars.

    This script downloads your calendar from WebDAV, determines the date range
    covered by events in the input ICS file, deletes all existing events that
    overlap with that date range, adds all events from the ICS file, and uploads
    the merged calendar back to the WebDAV server.

    Configuration is read from a YAML file (default: calendar_config.yml).
    Create this file with your calendar credentials and URL.

    BY DEFAULT, attendee information (ATTENDEE) and extended properties (X-*)
    are removed from imported events to import only core event data. The
    ORGANIZER property is preserved. Use --keep-attendees to preserve all
    attendee and extended information.

    PREREQUISITES:

        1. Install dependencies:
           pip install requests icalendar tyro pyyaml

        2. Create config file (calendar_config.yml):
           webdav_url: https://dav.mailbox.org/servlet/webdav.infostore/...
           username: your_username
           password: your_password

        3. Secure the config file:
           chmod 600 calendar_config.yml

        4. Add to .gitignore:
           echo "calendar_config.yml" >> .gitignore

    REQUIRED ARGUMENTS:

        ics                 Path to ICS file containing events to merge

    OPTIONAL ARGUMENTS:

        --config PATH       Path to config file (default: calendar_config.yml)
        --backup            Create backup before changes (default: True)
        --no-backup         Skip backup creation
        --dry-run           Preview without uploading (default: False)
        --backup-path PATH  Custom backup location (default: calendar_backup.ics)
        --verbose           Show detailed event lists (default: True)
        --no-verbose        Hide detailed event lists
        --keep-attendees    Keep ATTENDEE and X-* properties (default: False - they are removed)

    USAGE EXAMPLES:

        # Basic merge using default config file
        python3 calendar_merge.py events.ics

        # Use custom config file
        python3 calendar_merge.py events.ics --config ~/my_calendar.yml

        # Test without making changes (recommended first run)
        python3 calendar_merge.py events.ics --dry-run

        # Keep attendee information and X-* properties
        python3 calendar_merge.py events.ics --keep-attendees

        # Use environment variable for password
        export CALDAV_PASSWORD='your_password'
        python3 calendar_merge.py events.ics

    CONFIG FILE FORMAT (YAML):

        webdav_url: https://your-server.com/path/to/calendar.ics
        username: your_username
        password: your_password
        calendar_name: My Calendar  # optional

        SECURITY: Protect your config file with:
          chmod 600 calendar_config.yml
          echo "calendar_config.yml" >> .gitignore

    EXIT CODES:

        0 - Success
        1 - Error (authentication failed, file not found, network error, etc.)
    """
    print("=" * 70)
    print("CALENDAR MERGER - CalDAV + iCalendar")
    print("=" * 70)

    # Load configuration
    print(f"\n[0/6] Loading configuration from: {config}")
    try:
        cfg = load_config(config)
        print(f"  ✓ WebDAV URL: {cfg['webdav_url']}")
        print(f"  ✓ Username: {cfg['username']}")
        print(f"  ✓ Password: {'*' * 8} (from {cfg.get('password_source', 'config')})")
    except Exception as e:
        raise RuntimeError(f"Failed to load config: {e}")

    # Validate inputs
    if not ics.exists():
        raise FileNotFoundError(f"ICS file not found: {ics}")

    # 1. Download main calendar via WebDAV
    print("\n[1/6] Downloading main calendar via WebDAV...")
    main_cal = download_calendar_ics(cfg['webdav_url'], cfg['username'], cfg['password'])
    print_calendar_info(main_cal, "Main calendar (downloaded)")

    # Save backup
    if backup:
        print(f"\n[2/6] Creating backup...")
        save_backup(main_cal, backup_path)
    else:
        print("\n[2/6] Skipping backup (--no-backup specified)")

    # 2. Load second ICS
    print(f"\n[3/6] Loading input ICS file: {ics}")
    try:
        new_cal = Calendar.from_ical(ics.read_bytes())
    except Exception as e:
        raise RuntimeError(f"Failed to parse ICS file: {e}")

    print_calendar_info(new_cal, "Input ICS file")

    events = list(new_cal.walk('VEVENT'))
    if not events:
        raise ValueError("No VEVENTs found in ICS file")

    # 2a. By default, clean attendee and X-* properties
    if not keep_attendees:
        print(f"\n[3a/6] Cleaning imported events (removing ATTENDEE and X-* properties)...")
        new_cal, modified_count, attendees_removed = strip_calendar_properties(new_cal, verbose=True)
    else:
        print(f"\n[3a/6] Keeping all attendee and X-* properties (--keep-attendees specified)")

    # 3. Determine range - normalize all dates first
    print(f"\n[4/6] Determining date range from ICS file...")
    start_dts = []
    end_dts = []

    for e in events:
        s = e.get('dtstart').dt
        start_dts.append(normalize_to_datetime(s))

        if e.get('dtend'):
            end_dts.append(normalize_to_datetime(e.get('dtend').dt))
        elif isinstance(s, datetime):
            end_dts.append(normalize_to_datetime(s) + timedelta(hours=1))
        else:
            end_dts.append(normalize_to_datetime(s))

    first_dt = min(start_dts)
    last_dt = max(end_dts)
    print(f"  Date range: {first_dt.date()} to {last_dt.date()}")

    # 4. Delete events in range from main calendar
    print(f"\n[5/6] Deleting overlapping events from main calendar...")
    main_cal = delete_events_in_range(main_cal, first_dt, last_dt, verbose=verbose)

    # 5. Add new events to main calendar
    print(f"\n[6/6] Adding new events to main calendar...")
    main_cal = add_events(main_cal, new_cal, verbose=verbose)

    # 6. Upload modified calendar back via WebDAV
    print("\n" + "=" * 70)
    if dry_run:
        print("[DRY RUN] Would upload modified calendar to WebDAV")
        print(f"Final event count: {len(list(main_cal.walk('VEVENT')))}")
        print("No changes were made to the server.")
    else:
        print("Uploading modified calendar to WebDAV...")
        upload_calendar_ics(cfg['webdav_url'], cfg['username'], cfg['password'], main_cal)
        print(f"✓ Merge complete! Final event count: {len(list(main_cal.walk('VEVENT')))}")

    print("=" * 70)

if __name__ == "__main__":
    tyro.cli(main)
