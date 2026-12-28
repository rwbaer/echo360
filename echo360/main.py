"""
Echo360 Videos Downloader
Command-line entry point.

Updated for Python 3.11 and Selenium 4.55.

ChromeDriver and GeckoDriver are managed by Selenium Manager.
"""

import argparse
import logging
import os
import re
import shutil
import sys
import time

from datetime import datetime
from urllib.parse import urlparse

from .course import EchoCourse, EchoCloudCourse
from .downloader import EchoDownloader
from .echo_exceptions import EchoLoginError
from .utils import PERSISTENT_SESSION_FOLDER


_DEFAULT_BEFORE_DATE = datetime(2900, 1, 1).date()
_DEFAULT_AFTER_DATE = datetime(1100, 1, 1).date()

_LOGGER = logging.getLogger(__name__)


# ============================================================
# DATE HANDLING
# ============================================================

def try_parse_date(date_string, fmt="%Y-%m-%d"):
    try:
        return datetime.strptime(date_string, fmt).date()
    except ValueError:
        raise ValueError(
            f"Invalid date: {date_string}. Expected YYYY-MM-DD."
        )


# ============================================================
# COMMAND-LINE ARGUMENTS
# ============================================================

def handle_args():

    parser = argparse.ArgumentParser(
        description="Download lecture recordings from Echo360."
    )

    parser.add_argument(
        "url",
        metavar="ECHO360_URL",
        help="Full Echo360 course URL or course UUID.",
    )

    parser.add_argument(
        "--output",
        "-o",
        metavar="OUTPUT_PATH",
        help="Directory for downloaded recordings.",
    )

    parser.add_argument(
        "--after-date",
        metavar="YYYY-MM-DD",
        help="Download recordings on or after this date.",
    )

    parser.add_argument(
        "--before-date",
        metavar="YYYY-MM-DD",
        help="Download recordings on or before this date.",
    )

    parser.add_argument(
        "--unikey",
        "-u",
        help="University of Sydney username.",
    )

    parser.add_argument(
        "--password",
        "-p",
        help="University of Sydney password.",
    )

    parser.add_argument(
        "--setup-credentials",
        action="store_true",
        help="Open a visible browser for institutional login.",
    )

    parser.add_argument(
        "--persistent-session",
        "-P",
        action="store_true",
        help=(
            "Preserve browser session information in "
            f"{PERSISTENT_SESSION_FOLDER}."
        ),
    )

    parser.add_argument(
        "--download-phantomjs-binary",
        action="store_true",
        help="Legacy PhantomJS option (unsupported).",
    )

    browser_group = parser.add_mutually_exclusive_group()

    browser_group.add_argument(
        "--chrome",
        action="store_true",
        help="Use Chrome (default).",
    )

    browser_group.add_argument(
        "--firefox",
        action="store_true",
        help="Use Firefox.",
    )

    browser_group.add_argument(
        "--stealth",
        action="store_true",
        help="Use optional stealth Chrome driver.",
    )

    parser.add_argument(
        "--echo360cloud",
        action="store_true",
        help="Force Echo360 Cloud URL handling.",
    )

    parser.add_argument(
        "--interactive",
        "-i",
        action="store_true",
        help="Interactively select recordings.",
    )

    parser.add_argument(
        "--alternative_feeds",
        "-a",
        action="store_true",
        help="Attempt to download alternative video feeds.",
    )

    parser.add_argument(
        "--transcripts",
        "-T",
        action="store_true",
        help="Download transcripts alongside recordings.",
    )

    parser.add_argument(
        "--transcripts-only",
        "-t",
        action="store_true",
        help="Download transcripts without videos.",
    )

    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable detailed logging.",
    )

    redirect_group = parser.add_mutually_exclusive_group()

    redirect_group.add_argument(
        "--auto",
        action="store_true",
        help="Automatically detect Echo360 authentication.",
    )

    redirect_group.add_argument(
        "--manual",
        "-m",
        action="store_true",
        help="Manually continue after browser authentication.",
    )

    args = parser.parse_args()

    return args


# ============================================================
# LOGGING
# ============================================================

def setup_logging(enable_debug=False):

    logging_level = (
        logging.DEBUG if enable_debug else logging.INFO
    )

    # Use the working directory rather than the executable path.
    root_path = os.getcwd()

    log_path = os.path.join(
        root_path,
        "echo360Downloader.log",
    )

    logging.basicConfig(
        level=logging_level,
        format=(
            "[%(levelname)s: %(asctime)s] "
            "%(name)-12s %(message)s"
        ),
        datefmt="%m-%d %H:%M",
        filename=log_path,
        filemode="w",
        force=True,
    )

    console = logging.StreamHandler()

    console.setLevel(logging_level)

    console.setFormatter(
        logging.Formatter(
            "%(levelname)s: %(message)s"
        )
    )

    logging.getLogger("").addHandler(console)

    _LOGGER.debug(
        "Logging initialized: %s",
        log_path,
    )


# ============================================================
# URL HANDLING
# ============================================================

def parse_course_url(course_url, force_cloud=False):

    parsed = urlparse(course_url)

    # UUID-only input retains the original USYD behavior.
    if not parsed.scheme:

        if "/" in course_url or not course_url.strip():
            raise ValueError(
                "Provide a complete Echo360 URL or a course UUID."
            )

        return {
            "hostname": None,
            "uuid": course_url.strip(),
            "cloud": force_cloud,
        }

    if parsed.scheme not in ("http", "https"):
        raise ValueError(
            "Echo360 URL must begin with http:// or https://"
        )

    hostname = (
        f"{parsed.scheme}://{parsed.netloc}"
    )

    hostname_lower = parsed.netloc.lower()

    cloud = (
        force_cloud
        or "echo360.org" in hostname_lower
        or "echo360.net" in hostname_lower
    )

    # Reject Canvas launch URLs.
    if "instructure.com" in hostname_lower:
        raise ValueError(
            "This is a Canvas URL, not an Echo360 course URL. "
            "Open Echo360 through Canvas and copy the actual "
            "Echo360 course page URL."
        )

    if cloud:

        match = re.search(
            r"/section/([0-9a-fA-F-]{36})(?:/|$)",
            parsed.path,
        )

        if not match:
            raise ValueError(
                "Could not find an Echo360 Cloud section UUID "
                "in the supplied URL."
            )

        course_uuid = match.group(1)

    else:

        course_uuid = parsed.path.rstrip("/").split("/")[-1]

        if not course_uuid:
            raise ValueError(
                "Could not determine the course identifier."
            )

    return {
        "hostname": hostname,
        "uuid": course_uuid,
        "cloud": cloud,
    }


# ============================================================
# BROWSER AUTHENTICATION
# ============================================================

def run_setup_credential(
    driver,
    url,
    echo360_cloud=False,
    manual=False,
):

    if not url:
        raise ValueError(
            "A complete Echo360 URL is required for browser login."
        )

    driver.get(url)

    print()
    print("=" * 65)
    print("Echo360 Browser Authentication")
    print("=" * 65)

    print(
        "Complete your institutional login in the browser window."
    )

    if manual:

        input(
            "After completing login, type continue "
            "or press ENTER to proceed: "
        )

        return

    if echo360_cloud:

        print(
            "Monitoring browser session for Echo360 authentication."
        )

        try:

            while True:

                cookies = driver.get_cookies()

                authenticated = any(
                    "ECHO_JWT" in cookie.get("name", "")
                    for cookie in cookies
                )

                if authenticated:
                    print("Echo360 authentication detected.")
                    break

                time.sleep(2)

        except KeyboardInterrupt:

            print(
                "\nAuthentication monitoring interrupted."
            )

            raise

    else:

        input(
            "Press ENTER after completing authentication: "
        )


# ============================================================
# MAIN APPLICATION
# ============================================================

def main():

    args = handle_args()

    setup_logging(args.debug)

    _LOGGER.info("Starting Echo360 downloader")

    # --------------------------------------------------------
    # Validate options
    # --------------------------------------------------------

    if args.download_phantomjs_binary:
        raise RuntimeError(
            "PhantomJS is unsupported with Selenium 4.55. "
            "Use Chrome or Firefox instead."
        )

    if args.transcripts_only:
        args.transcripts = True

    # --------------------------------------------------------
    # Parse course URL
    # --------------------------------------------------------

    course_info = parse_course_url(
        args.url,
        force_cloud=args.echo360cloud,
    )

    course_hostname = course_info["hostname"]
    course_uuid = course_info["uuid"]
    using_echo360_cloud = course_info["cloud"]

    _LOGGER.debug(
        "Course hostname: %s",
        course_hostname,
    )

    _LOGGER.debug(
        "Course UUID: %s",
        course_uuid,
    )

    # --------------------------------------------------------
    # Output directory
    # --------------------------------------------------------

    if args.output:

        output_path = os.path.abspath(
            os.path.expanduser(args.output)
        )

    else:

        output_path = os.getcwd()

    os.makedirs(
        output_path,
        exist_ok=True,
    )

    _LOGGER.info(
        "Output directory: %s",
        output_path,
    )

    # --------------------------------------------------------
    # Date range
    # --------------------------------------------------------

    after_date = (
        try_parse_date(args.after_date)
        if args.after_date
        else _DEFAULT_AFTER_DATE
    )

    before_date = (
        try_parse_date(args.before_date)
        if args.before_date
        else _DEFAULT_BEFORE_DATE
    )

    if after_date > before_date:
        raise ValueError(
            "--after-date must not be later than --before-date."
        )

    date_range = (
        after_date,
        before_date,
    )

    # --------------------------------------------------------
    # Browser selection
    # --------------------------------------------------------

    webdriver_to_use = "chrome"

    if args.firefox:
        webdriver_to_use = "firefox"

    elif args.stealth:
        webdriver_to_use = "stealth"

    # Selenium Manager handles browser drivers.
    use_local_binary = False

    _LOGGER.info(
        "Selected browser: %s",
        webdriver_to_use,
    )

    # --------------------------------------------------------
    # Authentication options
    # --------------------------------------------------------

    setup_credential = args.setup_credentials

    if using_echo360_cloud:
        setup_credential = True

    # --------------------------------------------------------
    # Course initialization
    # --------------------------------------------------------

    if using_echo360_cloud:

        if not course_hostname:
            raise ValueError(
                "Echo360 Cloud requires a complete course URL."
            )

        course = EchoCloudCourse(
            course_uuid,
            course_hostname,
            args.alternative_feeds,
            skip_video_discovery=args.transcripts_only,
        )

    else:

        # Preserve the original delayed HLS import.
        from . import hls_downloader

        course = EchoCourse(
            course_uuid,
            course_hostname,
        )

    # --------------------------------------------------------
    # Initialize downloader
    # --------------------------------------------------------

    downloader = EchoDownloader(
        course=course,
        output_dir=output_path,
        date_range=date_range,
        username=args.unikey,
        password=args.password,
        setup_credential=setup_credential,
        use_local_binary=use_local_binary,
        webdriver_to_use=webdriver_to_use,
        interactive_mode=args.interactive,
        persistent_session=args.persistent_session,
        download_transcripts=args.transcripts,
        transcripts_only=args.transcripts_only,
    )

    # --------------------------------------------------------
    # Authenticate
    # --------------------------------------------------------

    try:

        if setup_credential:

            run_setup_credential(
                downloader._driver,
                args.url,
                echo360_cloud=using_echo360_cloud,
                manual=args.manual,
            )

            try:

                downloader._driver.set_window_size(
                    800,
                    600,
                )

            except Exception as exc:

                _LOGGER.warning(
                    "Unable to resize browser window: %s",
                    exc,
                )

        # ----------------------------------------------------
        # Download
        # ----------------------------------------------------

        downloader.download_all()

    except EchoLoginError:

        _LOGGER.error(
            "Echo360 authentication failed."
        )

        raise

    except KeyboardInterrupt:

        print(
            "\nDownload interrupted by user."
        )

        raise

    finally:

        try:
            downloader._driver.quit()
        except Exception:
            pass


# ============================================================
# DIRECT EXECUTION
# ============================================================

if __name__ == "__main__":
    main()
    