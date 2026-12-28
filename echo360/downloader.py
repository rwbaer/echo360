"""
Echo360 lecture downloader.

Updated for Python 3.11 and Selenium 4.55.
Uses Selenium Manager for Chrome and Firefox drivers.
"""

import logging
import os
import re
import sys
import warnings

import dateutil.parser
import pip_ensure_version
import selenium
import selenium.common.exceptions as seleniumException

from pick import pick
from selenium import webdriver
from selenium.webdriver.common.by import By

from .course import EchoCloudCourse
from .echo_exceptions import EchoLoginError
from .utils import PERSISTENT_SESSION_FOLDER, naive_versiontuple


warnings.filterwarnings(
    "ignore",
    category=UserWarning,
    module="selenium",
)

_LOGGER = logging.getLogger(__name__)


# ============================================================
# CHROME WEBDRIVER
# ============================================================

def build_chrome_driver(
    use_local_binary,
    selenium_version_ge_4100,
    setup_credential,
    user_agent,
    log_path,
    persistent_session,
):
    """
    Create Chrome WebDriver using Selenium Manager.

    Legacy parameters are retained for compatibility
    with the existing Echo360 application.
    """

    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service

    options = Options()

    if not setup_credential:
        options.add_argument("--headless=new")

    if persistent_session:
        folder_path = os.path.abspath(
            PERSISTENT_SESSION_FOLDER
        )
        os.makedirs(folder_path, exist_ok=True)
        options.add_argument(
            f"--user-data-dir={folder_path}"
        )

    options.add_argument("--window-size=1920,1080")

    if user_agent:
        options.add_argument(
            f"--user-agent={user_agent}"
        )

    service = Service()

    return webdriver.Chrome(
        service=service,
        options=options,
    )


# ============================================================
# FIREFOX WEBDRIVER
# ============================================================

def build_firefox_driver(
    use_local_binary,
    selenium_version_ge_4100,
    setup_credential,
    user_agent,
    log_path,
    persistent_session,
):
    """
    Create Firefox WebDriver using Selenium Manager.
    """

    from selenium.webdriver.firefox.options import Options
    from selenium.webdriver.firefox.service import Service

    options = Options()

    if not setup_credential:
        options.add_argument("-headless")

    if persistent_session:
        folder_path = os.path.abspath(
            PERSISTENT_SESSION_FOLDER
        )
        os.makedirs(folder_path, exist_ok=True)

        options.add_argument("-profile")
        options.add_argument(folder_path)

    if user_agent:
        options.set_preference(
            "general.useragent.override",
            user_agent,
        )

    service = Service()

    return webdriver.Firefox(
        service=service,
        options=options,
    )


# ============================================================
# STEALTH CHROME WEBDRIVER
# ============================================================

def build_stealth_driver(
    use_local_binary,
    selenium_version_ge_4100,
    setup_credential,
    user_agent,
    log_path,
    persistent_session,
):
    """
    Optional undetected-chromedriver integration.

    Compatibility depends on the installed
    undetected-chromedriver package.
    """

    pip_ensure_version.require_package(
        "undetected-chromedriver"
    )

    import undetected_chromedriver as uc

    options = uc.ChromeOptions()

    options.add_argument(
        "--window-size=1920,1080"
    )

    if user_agent:
        options.add_argument(
            f"--user-agent={user_agent}"
        )

    kwargs = {
        "options": options,
    }

    if persistent_session:
        folder_path = os.path.abspath(
            PERSISTENT_SESSION_FOLDER
        )
        os.makedirs(folder_path, exist_ok=True)
        kwargs["user_data_dir"] = folder_path

    if not setup_credential:
        options.add_argument("--headless=new")

    return uc.Chrome(**kwargs)


# ============================================================
# PHANTOMJS
# ============================================================

def build_phantomjs_driver(
    use_local_binary,
    selenium_version_ge_4100,
    setup_credential,
    user_agent,
    log_path,
    persistent_session,
):
    """
    PhantomJS is unsupported by Selenium 4.
    """

    raise RuntimeError(
        "PhantomJS is not supported by Selenium 4. "
        "Use --chrome or --firefox."
    )


# ============================================================
# ECHO360 DOWNLOADER CLASS
# ============================================================

class EchoDownloader:

    def __init__(
        self,
        course,
        output_dir,
        date_range,
        username,
        password,
        setup_credential,
        use_local_binary=False,
        webdriver_to_use="chrome",
        interactive_mode=False,
        persistent_session=False,
        download_transcripts=False,
        transcripts_only=False,
    ):

        self._course = course

        self.download_transcripts = (
            download_transcripts or transcripts_only
        )

        self.transcripts_only = transcripts_only

        root_path = os.getcwd()

        if (
            not output_dir
            or output_dir == "default_out_path"
        ):
            output_dir = root_path

        self._output_dir = os.path.abspath(output_dir)
        os.makedirs(self._output_dir, exist_ok=True)

        self._date_range = date_range
        self._username = username
        self._password = password
        self.interactive_mode = interactive_mode

        self.regex_replace_invalid = re.compile(
            r'[\\/:*?"<>|]'
        )

        log_path = os.path.join(
            root_path,
            "webdriver_service.log",
        )

        self._useragent = (
            "Mozilla/5.0 (iPad; CPU OS 6_0 like Mac OS X) "
            "AppleWebKit/536.26 (KHTML, like Gecko) "
            "Version/6.0 Mobile/10A5376e Safari/8536.25"
        )

        driver_builders = {
            "chrome": build_chrome_driver,
            "firefox": build_firefox_driver,
            "stealth": build_stealth_driver,
            "phantomjs": build_phantomjs_driver,
        }

        if webdriver_to_use not in driver_builders:
            raise ValueError(
                f"Unsupported WebDriver: {webdriver_to_use}"
            )

        driver_builder = driver_builders[
            webdriver_to_use
        ]

        self._driver = driver_builder(
            use_local_binary=use_local_binary,
            selenium_version_ge_4100=(
                naive_versiontuple(selenium.__version__)
                >= naive_versiontuple("4.10.0")
            ),
            setup_credential=setup_credential,
            user_agent=self._useragent,
            log_path=log_path,
            persistent_session=persistent_session,
        )

        self.setup_credential = setup_credential

        self._course.set_driver(self._driver)

        self._videos = []


    # ========================================================
    # LOGIN
    # ========================================================

    def login(self):

        self._driver.get(self._course.url)

        if self.find_element_by_partial_id(
            "username"
        ) is not None:

            self.loginWithCredentials()

        else:

            page_source = self._driver.page_source

            if (
                "<html><head></head><body></body></html>"
                in page_source
            ):

                print("Failed!")
                print(
                    "  > Failed to connect to server. "
                    "Check your internet connection."
                )

                _LOGGER.debug(
                    "Network appears unavailable."
                )

                _LOGGER.debug(
                    "Page at %s: %s",
                    self._course.url,
                    page_source,
                )

                raise EchoLoginError(self._driver)

            elif "check your URL" in page_source:

                print("Failed!")
                print(
                    "  > Failed to connect to course page. "
                    "Check the course UUID."
                )

                _LOGGER.debug(
                    "Invalid course page: %s",
                    self._course.url,
                )

                raise EchoLoginError(self._driver)

            else:

                print("INFO: No need to login :)")

                _LOGGER.debug(
                    "No username field found."
                )

                _LOGGER.debug(
                    "Login page at %s: %s",
                    self._course.url,
                    page_source,
                )

        if not isinstance(
            self._course,
            EchoCloudCourse,
        ):
            self.retrieve_real_uuid()

        print("Done!")


    # ========================================================
    # CREDENTIAL LOGIN
    # ========================================================

    def loginWithCredentials(self):

        _LOGGER.debug(
            "Logging in with credentials"
        )

        if (
            self._username is None
            or self._password is None
        ):

            print("Credentials needed...")

            if self._username is None:
                self._username = input("Unikey: ")

            if self._password is None:
                import getpass

                self._password = getpass.getpass(
                    "Password for {}: ".format(
                        self._username
                    )
                )

        user_name = self.find_element_by_partial_id(
            "username"
        )

        if user_name is None:
            raise EchoLoginError(self._driver)

        user_name.clear()
        user_name.send_keys(self._username)

        user_passwd = self.find_element_by_partial_id(
            "password"
        )

        if user_passwd is None:
            raise EchoLoginError(self._driver)

        user_passwd.clear()
        user_passwd.send_keys(self._password)

        try:

            login_btn = self._driver.find_element(
                By.ID,
                "login-btn",
            )

            login_btn.submit()

        except seleniumException.NoSuchElementException:

            from selenium.webdriver.common.keys import Keys

            user_passwd.send_keys(Keys.RETURN)

        if self.find_element_by_partial_id(
            "username"
        ) is not None:

            print("Failed!")
            print(
                "  > Login unsuccessful. "
                "Check your username and password."
            )

            raise EchoLoginError(self._driver)


    # ========================================================
    # DOWNLOAD ALL
    # ========================================================

    def download_all(self):

        if self.setup_credential:

            sys.stdout.write(
                ">> Assuming browser login is complete.\n"
            )

        else:

            sys.stdout.write(
                '>> Logging into "{}"... '.format(
                    self._course.url
                )
            )

            sys.stdout.flush()

            self.login()

        sys.stdout.write(
            ">> Retrieving Echo360 Course Info... "
        )

        sys.stdout.flush()

        videos = self._course.get_videos().videos

        print("Done!")

        course_folder_name = (
            self.regex_replace_invalid.sub(
                "_",
                str(self._course.nice_name).strip(),
            )
        )

        if course_folder_name in ("", ".", ".."):
            course_folder_name = "Echo360_Course"

        self._output_dir = os.path.join(
            self._output_dir,
            course_folder_name,
        )

        os.makedirs(
            self._output_dir,
            exist_ok=True,
        )

        filtered_videos = [
            video
            for video in videos
            if self._in_date_range(video.date)
        ]

        videos_to_be_download = []

        for video in reversed(filtered_videos):

            lecture_number = self._find_pos(
                videos,
                video,
            )

            sub_videos = list(
                video.get_all_parts()
            )

            for sub_i, sub_video in reversed(
                list(enumerate(sub_videos))
            ):

                sub_lecture_num = lecture_number + 1

                if len(sub_videos) > 1:
                    sub_lecture_num = "{}.{}".format(
                        sub_lecture_num,
                        sub_i + 1,
                    )

                title = "Lecture {} [{}]".format(
                    sub_lecture_num,
                    sub_video.title,
                )

                filename = self._get_filename(
                    self._course.course_id,
                    sub_video.date,
                    title,
                )

                videos_to_be_download.append(
                    (filename, sub_video)
                )

        if self.interactive_mode:

            if not videos_to_be_download:
                print(
                    "No recordings available for selection."
                )
                return

            title = (
                "Select video(s) to download "
                "(SPACE to mark, ENTER to continue):"
            )

            selected = pick(
                [
                    video[0]
                    for video in videos_to_be_download
                ],
                title,
                multiselect=True,
                min_selection_count=1,
            )

            videos_to_be_download = [
                videos_to_be_download[item[1]]
                for item in selected
            ]

        print("=" * 60)

        print(
            "    Course: {}".format(
                self._course.nice_name
            )
        )

        print(
            "      Total videos to download: "
            "{} out of {}".format(
                len(videos_to_be_download),
                len(videos),
            )
        )

        print("=" * 60)

        downloaded_videos = []

        for filename, video in videos_to_be_download:

            downloaded = False

            if self.transcripts_only:
                pass

            elif video.url is False:

                print(
                    ">> Skipping Lecture '{}' because "
                    "it contains no video.".format(
                        filename
                    )
                )

            else:

                downloaded = video.download(
                    self._output_dir,
                    filename,
                )

            if self.download_transcripts:

                transcript_downloaded = (
                    video.download_transcript(
                        self._output_dir,
                        filename,
                    )
                )

                downloaded = (
                    downloaded or transcript_downloaded
                )

            if downloaded:
                downloaded_videos.insert(
                    0,
                    filename,
                )

        print(
            self.success_msg(
                self._course.course_name,
                downloaded_videos,
            )
        )

        self._driver.quit()


    # ========================================================
    # PROPERTIES
    # ========================================================

    @property
    def useragent(self):
        return self._useragent

    @useragent.setter
    def useragent(self, useragent):
        self._useragent = useragent


    # ========================================================
    # INTERNAL METHODS
    # ========================================================

    def _initialize(self, echo_course):
        self._driver.get(self._course.url)

    def _get_filename(self, course, date, title):

        if course:
            filename = "{} - {} - {}".format(
                course,
                date,
                title[:150],
            )
        else:
            filename = "{} - {}".format(
                date,
                title[:150],
            )

        return self.regex_replace_invalid.sub(
            "_",
            filename,
        )

    def _in_date_range(self, date_string):

        the_date = dateutil.parser.parse(
            date_string
        ).date()

        return (
            self._date_range[0]
            <= the_date
            <= self._date_range[1]
        )

    def _find_pos(self, videos, the_video):
        return videos.index(the_video)

    def success_msg(self, course_name, videos):

        bar = "=" * 65

        msg = "\n{}\n".format(bar)

        msg += "    Course: {}".format(
            self._course.nice_name
        )

        msg += "\n{}\n".format(bar)

        msg += "    Successfully downloaded:\n"

        for filename in videos:
            msg += "        {}\n".format(filename)

        msg += "{}\n".format(bar)

        return msg

    def find_element_by_partial_id(self, element_id):

        try:

            return self._driver.find_element(
                By.XPATH,
                "//*[contains(@id,'{}')]".format(
                    element_id
                ),
            )

        except seleniumException.NoSuchElementException:
            return None

    def retrieve_real_uuid(self):

        uuid_match = re.search(
            r"/ess/client/section/"
            r"([0-9a-zA-Z]{8}-"
            r"[0-9a-zA-Z]{4}-"
            r"[0-9a-zA-Z]{4}-"
            r"[0-9a-zA-Z]{4}-"
            r"[0-9a-zA-Z]{12})",
            self._driver.page_source,
        )

        if uuid_match is not None:
            self._course._uuid = uuid_match.group(1)
            