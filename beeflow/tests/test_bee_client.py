import os
import base64
import tarfile
import pytest
import jsonpickle
import logging
from beeflow.client import bee_client
from beeflow.common.db import client_db
from beeflow.common.object_models import Task, Workflow
from beeflow.common.parser.formats import WorkflowFormat
from requests.exceptions import ConnectionError
from pathlib import Path
import subprocess

from beeflow.wf_manager.models import ListWorkflowsResponse, WorkflowInfo


@pytest.fixture(autouse=True)
def reset_short_id_len():
    original = bee_client.short_id_len
    yield
    bee_client.short_id_len = original


def test_clienterror():
    """Regression test ClientError."""
    msg = "test_msg"
    with pytest.raises(bee_client.ClientError, match=msg):
        raise bee_client.ClientError(msg)


def test_warn(capsys):
    """Regression test warn."""
    bee_client.warn("foo", "bar")
    cap = capsys.readouterr()
    assert cap.err == "foo bar\n"


def test_db_path(mocker):
    """Regression test db_path."""
    mocker.patch(
        "beeflow.common.config_driver.BeeConfig.get", return_value="/fake/path/"
    )
    path = bee_client.db_path()
    assert path == "/fake/path/client.db"


def test_setup_hostname(mocker):
    """Regression test setup_hostname."""
    db = mocker.Mock()
    test_path = "/fake/path/client.db"
    mocker.patch("beeflow.client.bee_client.db_path", return_value=test_path)
    connect_db = mocker.patch("beeflow.common.db.bdb.connect_db", return_value=db)
    start_hn = "test_hostname"
    bee_client.setup_hostname(start_hn)
    connect_db.assert_called_once_with(client_db, test_path)
    db.info.set_hostname.assert_called_once_with(start_hn)


def test_get_hostname(mocker):
    """Regression test get_hostname."""
    db = mocker.Mock()
    exp_hn = "fake_hostname"
    db.info.get_hostname.return_value = exp_hn
    test_path = "/fake/path/client.db"
    mocker.patch("beeflow.client.bee_client.db_path", return_value=test_path)
    connect_db = mocker.patch("beeflow.common.db.bdb.connect_db", return_value=db)
    curr_hn = bee_client.get_hostname()
    connect_db.assert_called_once_with(client_db, test_path)
    db.info.get_hostname.assert_called_once()
    assert curr_hn == exp_hn


def test_set_backend_statue(mocker):
    """Regression test set_backend_status."""
    db = mocker.Mock()
    test_path = "/fake/path/client.db"
    mocker.patch("beeflow.client.bee_client.db_path", return_value=test_path)
    connect_db = mocker.patch("beeflow.common.db.bdb.connect_db", return_value=db)
    new_status = "test_status"
    bee_client.set_backend_status(new_status)
    connect_db.assert_called_once_with(client_db, test_path)
    db.info.set_backend_status.assert_called_once_with(new_status)


def test_check_backend_statue(mocker):
    """Regression test set_backend_status."""
    db = mocker.Mock()
    exp_status = "test_status"
    db.info.get_backend_status.return_value = exp_status
    test_path = "/fake/path/client.db"
    mocker.patch("beeflow.client.bee_client.db_path", return_value=test_path)
    connect_db = mocker.patch("beeflow.common.db.bdb.connect_db", return_value=db)
    status = bee_client.check_backend_status()
    connect_db.assert_called_once_with(client_db, test_path)
    db.info.get_backend_status.assert_called_once()
    assert status == exp_status


def test_reset_client_db(mocker):
    """Regression test reset_client_db."""
    setup_hostname = mocker.patch("beeflow.client.bee_client.setup_hostname")
    set_backend_status = mocker.patch("beeflow.client.bee_client.set_backend_status")
    bee_client.reset_client_db()
    setup_hostname.assert_called_once_with("")
    set_backend_status.assert_called_once_with("")


@pytest.mark.parametrize(
    "curr_alloc, command, warns, did_exit, did_reset_client_db, did_setup_hostname",
    [
        (
            True,
            True,
            [
                'beeflow was started on "bad_hostname" and you are trying to run a command on "test_hostname".'
            ],
            True,
            False,
            False,
        ),
        (
            True,
            False,
            [
                'beeflow was started on compute node "test_hostname" and it is still running. '
            ],
            True,
            False,
            False,
        ),
        (False, True, ["beeflow has not been started!"], True, False, False),
        (
            False,
            False,
            [
                "beeflow was started on a compute node (no longer owned by user) and not stopped correctly. ",
                "Resetting client database.",
            ],
            False,
            True,
            True,
        ),
    ],
)
def test_check_backend_jobs(
    mocker,
    curr_alloc,
    command,
    warns,
    did_exit,
    did_reset_client_db,
    did_setup_hostname,
):
    start_hn = "test_hostname"
    user_name = "test_user"
    resp = mocker.Mock()
    get_hostname = mocker.patch("beeflow.client.bee_client.get_hostname")
    # command is only true if this is true
    if command:
        get_hostname_return_value = "bad_hostname"
    else:
        get_hostname_return_value = start_hn
    get_hostname.return_value = get_hostname_return_value
    if curr_alloc:
        resp.stdout.splitlines.return_value = get_hostname_return_value
    else:
        resp.stdout.splitlines.return_value = "not_curr_alloc_hostname"
    mocker.patch("getpass.getuser", return_value=user_name)
    sp_run = mocker.patch("subprocess.run", return_value=resp)
    warn = mocker.patch("beeflow.client.bee_client.warn")
    sys_exit = mocker.patch("sys.exit")
    reset_client_db = mocker.patch("beeflow.client.bee_client.reset_client_db")
    setup_hostname = mocker.patch("beeflow.client.bee_client.setup_hostname")
    bee_client.check_backend_jobs(start_hn, command)
    exp_warn_calls = [mocker.call(arg) for arg in warns]
    assert warn.call_args_list == exp_warn_calls
    if did_exit:
        sys_exit.assert_called_once_with(1)
    if did_reset_client_db:
        reset_client_db.assert_called_once_with()
    if did_setup_hostname:
        setup_hostname.assert_called_once_with(start_hn)


@pytest.mark.parametrize(
    "hostname, status, did_warn, did_exit, did_check_backend_jobs",
    [
        ("bad_hostname", "", True, True, False),
        ("bad_hostname", "true", False, False, True),
        # these cases shouldn't do anything
        ("test_hostname", "", False, False, False),
        ("", "", False, False, False),
    ],
)
def test_check_db_flags(
    mocker, hostname, status, did_warn, did_exit, did_check_backend_jobs
):
    """Regression test check_db_flags."""
    start_hn = "test_hostname"
    mocker.patch("beeflow.client.bee_client.get_hostname", return_value=hostname)
    mocker.patch("beeflow.client.bee_client.check_backend_status", return_value=status)
    check_backend_jobs = mocker.patch("beeflow.client.bee_client.check_backend_jobs")
    warn = mocker.patch("beeflow.client.bee_client.warn")
    sys_exit = mocker.patch("sys.exit")
    bee_client.check_db_flags(start_hn)
    if did_warn:
        warn.assert_called_once_with(
            'Error: beeflow is already running on "bad_hostname".'
        )
    if did_exit:
        sys_exit.assert_called_once_with(1)
    if did_check_backend_jobs:
        check_backend_jobs.assert_called_once_with(start_hn)


@pytest.mark.parametrize(
    "hostname, status, this_warn, did_exit, did_check_backend_jobs",
    [
        (
            "bad_hostname",
            "",
            'beeflow was started on "bad_hostname" and you are trying to run a command on "test_hostname".',
            True,
            False,
        ),
        ("bad_hostname", "true", None, False, True),
        ("", "", "beeflow has not been started!", True, False),
        # this case shouldn't do anything
        ("test_hostname", "", None, False, False),
    ],
)
def test_check_hostname(
    mocker, hostname, status, this_warn, did_exit, did_check_backend_jobs
):
    """Regression test check_hostname."""
    curr_hn = "test_hostname"
    mocker.patch("beeflow.client.bee_client.get_hostname", return_value=hostname)
    mocker.patch("beeflow.client.bee_client.check_backend_status", return_value=status)
    check_backend_jobs = mocker.patch("beeflow.client.bee_client.check_backend_jobs")
    warn = mocker.patch("beeflow.client.bee_client.warn")
    sys_exit = mocker.patch("sys.exit")
    bee_client.check_hostname(curr_hn)
    if this_warn is not None:
        warn.assert_called_once_with(this_warn)
    if did_exit:
        sys_exit.assert_called_once_with(1)
    if did_check_backend_jobs:
        check_backend_jobs.assert_called_once_with(curr_hn, command=True)


@pytest.mark.parametrize(
    "msg, include_caller, exp_err",
    [
        ("test msg", True, "Test_error_exit: test msg"),
        ("test msg", False, "test msg"),
    ],
)
def test_error_exit(mocker, msg, include_caller, exp_err):
    """Regression test error_exit."""
    mocker.patch("beeflow.client.bee_client._INTERACTIVE", False)
    with pytest.raises(bee_client.ClientError, match=exp_err):
        bee_client.error_exit(msg, include_caller)


@pytest.mark.parametrize(
    "msg, include_caller, exp_err",
    [
        ("test msg", True, "Test_error_exit_int: test msg\n"),
        ("test msg", False, "test msg\n"),
    ],
)
def test_error_exit_int(capsys, mocker, msg, include_caller, exp_err):
    """Regression test error_exit for interactive."""
    mocker.patch("beeflow.client.bee_client._INTERACTIVE", True)
    sys_exit = mocker.patch("sys.exit")
    bee_client.error_exit(msg, include_caller)
    cap = capsys.readouterr()
    sys_exit.assert_called_once_with(1)
    assert cap.err == exp_err


@pytest.mark.parametrize(
    "status_code, key, exp_ret, exp_file",
    [
        (200, "", True, ""),
        (500, "some key", True, ""),
        (500, "error", False, "args: -f my_file.p\n"),
    ],
)
def test_error_handler(tmpdir, mocker, status_code, key, exp_ret, exp_file):
    error_exit = mocker.patch("beeflow.client.bee_client.error_exit")
    mocker.patch("time.time", return_value=1)
    mocker.patch("sys.argv", ["-f", "my_file.p"])
    fake_resp = mocker.Mock()
    fake_resp.status_code = status_code
    fake_resp.json.return_value = {key: ""}
    with tmpdir.as_cwd():
        ret = bee_client.error_handler(fake_resp)
        if exp_ret:
            # it just returns the response we gave
            assert ret == fake_resp
        else:
            assert ret == None
        if exp_file:
            assert os.path.isfile("bee-error-1.log")
            with open("bee-error-1.log", "r", encoding="utf-8") as f:
                file_cont = f.read()
            assert file_cont == exp_file


def test_wfm_conn(mocker):
    """Regression test _wfm_conn."""
    Connection = mocker.patch("beeflow.client.bee_client.Connection")
    mocker.patch("beeflow.common.paths.wfm_socket", return_value="/fake/path/")
    bee_client._wfm_conn()
    Connection.assert_called_once_with(
        "/fake/path/", error_handler=bee_client.error_handler
    )


def test_resource():
    """Regression test _resource."""
    ret = bee_client._resource(tag="tag")
    assert ret == "bee_wfm/v1/jobs/tag"


@pytest.mark.parametrize(
    "input_data",
    [[{"wf_name": "checkpoint_test", "wf_id": "8df4418a6d1b42f2bda87c7a07f2c00d", "wf_status": "Archived"}]],
)
def test_get_wf_list(mocker, input_data):
    """Regression test get_wf_list."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"workflow_info_list": input_data}
    mock_conn = mocker.Mock()
    mock_conn.get.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    result = bee_client.get_wf_list()
    # this should just decode back to the data we gave it
    assert result[0].model_dump() == input_data[0]


def test_get_wf_list_except(mocker):
    """Regression test get_wf_list when ConnectionError"""
    mock_conn = mocker.Mock()
    mock_conn.get.side_effect = ConnectionError()
    mocker.patch("beeflow.client.bee_client.get_hostname", return_value="test_hostname")
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    with pytest.raises(
        bee_client.ClientError, match="Get_wf_list: Could not reach WF Manager."
    ):
        result = bee_client.get_wf_list()


def test_get_wf_list_except_exit(mocker):
    """Regression test get_wf_list when ConnectionError and no hostname."""
    warn = mocker.patch("beeflow.client.bee_client.warn")
    mock_conn = mocker.Mock()
    mock_conn.get.side_effect = ConnectionError()
    mocker.patch("beeflow.client.bee_client.get_hostname", return_value="")
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    with pytest.raises(SystemExit):
        bee_client.get_wf_list()
    warn.assert_called_once_with("beeflow has not been started!")


def test_get_wf_list_500(mocker):
    """Regression test get_wf_list with error code."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = 500
    mock_conn = mocker.Mock()
    mock_conn.get.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    with pytest.raises(
        bee_client.ClientError,
        match="Get_wf_list: WF Manager did not return workflow list",
    ):
        result = bee_client.get_wf_list()


@pytest.mark.parametrize(
    "id_list, exp_id_len",
    [
        (
            [
                "acd96a4ece434649abee1622c80e39e1",
                "c34e865453cf43b1b3759c60c78c43c1",
                "8df4418a6d1b42f2bda87c7a07f2c00d",
                "a5554c4138294427a9eb0a9f89215cee",
                "e50d8669595a4b05b841bc7b5336c721",
            ],
            6,
        ),
        (
            [
                "123456" + "ece434649abee1622c80e39e1",
                "123456" + "5453cf43b1b3759c60c78c43c1",
                "123456" + "8a6d1b42f2bda87c7a07f2c00d",
                "123456" + "4138294427a9eb0a9f89215cee",
                "123456" + "69595a4b05b841bc7b5336c721",
            ],
            7,
        ),
    ],
)
def test_check_short_id_collision(mocker, id_list, exp_id_len):
    """Regression test check_short_id_collision."""
    workflow_list = [WorkflowInfo(wf_name="", wf_id=this_id, wf_status="") for this_id in id_list]
    mocker.patch("beeflow.client.bee_client.get_wf_list", return_value=workflow_list)
    bee_client.check_short_id_collision()
    assert bee_client.short_id_len == exp_id_len


def test_check_short_id_collision_runtime(mocker):
    """Regression test check_short_id_collision for multiple matches."""
    workflow_list = [WorkflowInfo(wf_name="", wf_id="acd96a4ece434649abee1622c80e39e1", wf_status="") for i in range(3)]
    mocker.patch("beeflow.client.bee_client.get_wf_list", return_value=workflow_list)
    with pytest.raises(
        RuntimeError, match="collision detected between two full workflow IDs"
    ):
        bee_client.check_short_id_collision()


def test_check_short_id_collision_no_jobs(mocker, capsys):
    """Regression test check_short_id_collision when no jobs."""
    mocker.patch("beeflow.client.bee_client.get_wf_list", return_value=[])
    bee_client.check_short_id_collision()
    cap = capsys.readouterr()
    assert cap.out == "There are currently no jobs.\n"


@pytest.mark.parametrize(
    "id_list, wf_id, exp_long_wf_id",
    [
        (
            [
                "acd96a4ece434649abee1622c80e39e1",
                "c34e865453cf43b1b3759c60c78c43c1",
                "8df4418a6d1b42f2bda87c7a07f2c00d",
                "a5554c4138294427a9eb0a9f89215cee",
                "e50d8669595a4b05b841bc7b5336c721",
            ],
            "c34e86",
            "c34e865453cf43b1b3759c60c78c43c1",
        ),
        (
            [
                "123456" + "ece434649abee1622c80e39e1",
                "123456" + "5453cf43b1b3759c60c78c43c1",
                "123456" + "8a6d1b42f2bda87c7a07f2c00d",
                "123456" + "4138294427a9eb0a9f89215cee",
                "123456" + "69595a4b05b841bc7b5336c721",
            ],
            "123456e",
            "123456ece434649abee1622c80e39e1",
        ),
    ],
)
def test_match_short_id(mocker, id_list, wf_id, exp_long_wf_id):
    """Regression test match_short_id."""
    workflow_list = [WorkflowInfo(wf_name="", wf_id=this_id, wf_status="") for this_id in id_list]
    mocker.patch("beeflow.client.bee_client.get_wf_list", return_value=workflow_list)
    long_wf_id = bee_client.match_short_id(wf_id)
    assert long_wf_id == exp_long_wf_id


def test_match_short_id_without_wf_id():
    """Test that wf_id returns none if no parameter is passed in"""
    long_wf_id = bee_client.match_short_id(None)
    assert long_wf_id == None


@pytest.mark.parametrize(
    "id_list, wf_id, exception, match",
    [
        (
            ["acd96a4ece434649abee1622c80e39e1"] * 2,
            "acd96a",
            bee_client.ClientError,
            "provided workflow ID ambiguous",
        ),
        (
            ["acd96a4ece434649abee1622c80e39e1"],
            "abc123",
            bee_client.ClientError,
            "No matching workflow ID found",
        ),
        (
            [],
            "",
            SystemExit,
            "There are currently no workflows.",
        ),
    ],
)
def test_match_sort_id_errors(mocker, id_list, wf_id, exception, match):
    """Regression match_sort_id errors."""
    workflow_list = [WorkflowInfo(wf_name="", wf_id=this_id, wf_status="") for this_id in id_list]
    mocker.patch("beeflow.client.bee_client.get_wf_list", return_value=workflow_list)
    with pytest.raises(exception, match=match):
        bee_client.match_short_id(wf_id)


@pytest.mark.parametrize(
    "exp_status",
    ["Running", "Archived", "FakeStatus"],
)
def test_get_wf_status(mocker, exp_status):
    """Regression test get_wf_status."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"wf_status": exp_status}
    mock_conn = mocker.Mock()
    mock_conn.get.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    # the wf_id is not used since we mock the request
    status = bee_client.get_wf_status("123456")
    assert status == exp_status


@pytest.mark.parametrize(
    "status_code, side_effect, exception, match",
    [
        (
            500,
            None,
            bee_client.ClientError,
            "Could not successfully query workflow manager",
        ),
        (200, ConnectionError(), bee_client.ClientError, "Could not reach WF Manager."),
    ],
)
def test_get_wf_status_errors(mocker, status_code, side_effect, exception, match):
    """Regression test get_wf_status errors."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = status_code
    fake_resp.json.return_value = {"wf_status": "FakeStatus"}
    mock_conn = mocker.Mock()
    mock_conn.get.return_value = fake_resp
    mocker.patch(
        "beeflow.client.bee_client._wfm_conn",
        return_value=mock_conn,
        side_effect=side_effect,
    )
    with pytest.raises(exception, match=match):
        bee_client.get_wf_status("123456")


@pytest.mark.parametrize(
    "msg",
    ["msg1", "msg2"],
)
def test_start(mocker, capsys, msg):
    """Regression test start."""
    exp_msg = msg + "\n"
    fake_resp = mocker.Mock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"msg": msg}
    mock_conn = mocker.Mock()
    mock_conn.post.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    # the wf_id is not used since we mock the request
    bee_client.start("123456")
    cap = capsys.readouterr()
    print(cap.out)
    assert cap.out == exp_msg


@pytest.mark.parametrize(
    "status_code, side_effect, exception, match",
    [
        (200, ConnectionError(), bee_client.ClientError, "Could not reach WF Manager."),
        (
            400,
            None,
            bee_client.ClientError,
            "Could not start workflow. It may have already been started",
        ),
        (500, None, bee_client.ClientError, "Starting 123456 failed."),
    ],
)
def test_start_errors(mocker, status_code, side_effect, exception, match):
    """Regression test start errors."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = status_code
    fake_resp.json.return_value = {"msg": ""}
    mock_conn = mocker.Mock()
    mock_conn.post.return_value = fake_resp
    mocker.patch(
        "beeflow.client.bee_client._wfm_conn",
        return_value=mock_conn,
        side_effect=side_effect,
    )
    with pytest.raises(exception, match=match):
        bee_client.start("123456")


def test_package(tmpdir, capsys):
    """Regression test package."""
    exp_out = "Package wf.tgz created successfully\n"
    wf_path = Path(str(tmpdir / "wf"))
    wf_path.mkdir()
    package_dest = Path(str(tmpdir / "dest"))
    package_dest.mkdir()
    exp_path = package_dest / "wf.tgz"
    with tmpdir.as_cwd():
        # make some file in the wf_path so something is tar'd
        open("filename.txt", "w").close()
        package_path = bee_client.package(wf_path, package_dest)
    cap = capsys.readouterr()
    assert cap.out == exp_out
    assert package_path == exp_path


@pytest.mark.parametrize(
    "isdir, return_code, exception, match",
    [
        (False, 0, bee_client.ClientError, "is not a valid directory"),
        (True, 1, bee_client.ClientError, "Package failed"),
    ],
)
def test_package_errors(mocker, tmpdir, isdir, return_code, exception, match):
    """Regression test package errors."""
    wf_path = Path(str(tmpdir / "wf"))
    package_dest = Path(str(tmpdir))
    mocker.patch("os.path.isdir", return_value=isdir)
    sp_run = mocker.patch("subprocess.run")
    sp_run.return_code = return_code
    with tmpdir.as_cwd(), pytest.raises(exception, match=match):
        package_path = bee_client.package(wf_path, package_dest)


@pytest.mark.parametrize(
    "wf_status, input_val, status_code, side_effect, exception, match, exp_out",
    [
        (
            "Cancelled",
            "yes",
            202,
            None,
            None,
            "",
            """Workflows to be removed:
Name\tID\tStatus
test_wf\t123456\tCancelled
Workflow 123456 removed!
""",
        ),
        (
            "Archived/Failed",
            "n",
            0,
            None,
            None,
            "Workflow(s) not removed",
            """Workflows to be removed:
Name\tID\tStatus
test_wf\t123456\tArchived/Failed
Workflow(s) not removed.
"""
        ),
        (
            "Paused",
            "y",
            0,
            None,
            None,
            None,
            """Workflows to be removed:
Name\tID\tStatus
test_wf\t123456\tPaused
WF Manager could not remove workflow 123456.
"""
        ),
        (
            "Archived",
            "y",
            202,
            ConnectionError(),
            bee_client.ClientError,
            "Could not reach WF Manager",
            """Workflows to be removed:
Name\tID\tStatus
test_wf\t123456\tArchived
""",
        ),
        (
            "Running",
            "y",
            0,
            None,
            None,
            "",
            """Workflows to be removed:
Name\tID\tStatus
test_wf\t123456\tRunning
Workflow 123456 is Running cannot remove.
""",
        ),
    ],
)
def test_remove(
    mocker,
    capsys,
    wf_status,
    input_val,
    status_code,
    side_effect,
    exception,
    match,
    exp_out,
):
    """Regression test remove."""
    mocker.patch("beeflow.client.bee_client.get_wf_status", return_value=wf_status)
    mocker.patch("builtins.input", return_value=input_val)
    mocker.patch("beeflow.client.bee_client.get_wf_list", return_value=[WorkflowInfo(wf_name="test_wf", wf_id="123456", wf_status=wf_status)])
    fake_resp = mocker.Mock()
    fake_resp.status_code = status_code
    fake_resp.text = "fake text"
    mock_conn = mocker.Mock()
    mock_conn.delete.return_value = fake_resp
    mocker.patch(
        "beeflow.client.bee_client._wfm_conn",
        return_value=mock_conn,
        side_effect=side_effect,
    )
    if exception:
        with pytest.raises(exception, match=match):
            bee_client.remove(["123456"], all_=False)
    else:
        bee_client.remove(["123456"], all_=False)
    cap = capsys.readouterr()
    assert cap.out == exp_out

@pytest.mark.parametrize(
    "wf_info_list, requested_ids, exp_out_parts, ret_val",
    [
        (
            [
                WorkflowInfo(wf_name="wf1", wf_id="111112", wf_status="Archived"),
                WorkflowInfo(wf_name="wf2", wf_id="111111", wf_status="Archived"),
                WorkflowInfo(wf_name="wf2", wf_id="222222", wf_status="Archived"),
                WorkflowInfo(wf_name="wf3", wf_id="333333", wf_status="Archived"),
            ],
            [
                "1111",
                "2222",
                "3333",
                "4444"
            ],
            ["""User provided workflow id 1111 is ambiguous and matches multiple stored workflow IDs:
 - 111111
 - 111112""",
"""User provided workflow id 4444 did not match any stored workflow ID."""],
            ["222222", "333333"]
        )
    ]
)
def test_match_short_ids(
        mocker,
        capsys,
        wf_info_list,
        requested_ids,
        exp_out_parts,
        ret_val
):
    mocker.patch("beeflow.client.bee_client.get_wf_list", return_value=wf_info_list)
    mocker.patch("builtins.input", return_value="yes")
    mock_conn = mocker.Mock()
    fake_resp = mocker.Mock()
    fake_resp.status_code = 202
    mock_conn.delete.return_value = fake_resp
    mocker.patch(
        "beeflow.client.bee_client._wfm_conn",
        return_value=mock_conn,
    )

    found_ids = bee_client.match_short_ids(requested_ids)
    assert set(found_ids) == set(ret_val)
    cap = capsys.readouterr()
    assert all(exp_out_parts[i] in cap.out for i in range(len(exp_out_parts)))


def test_unpackage(tmp_path):
    """Regression test unpackage."""
    # make a dummy tar to use
    wf_name = "my_wf"
    test_dir = tmp_path / wf_name
    test_dir.mkdir()
    (test_dir / "file.txt").write_text("test file")
    package_path = tmp_path / (wf_name + ".tgz")
    subprocess.run(
        ["tar", "czf", str(package_path), "-C", str(tmp_path), wf_name], check=True
    )
    dest_path = tmp_path / "dest"
    dest_path.mkdir()
    exp_path = dest_path / wf_name
    wf_path = bee_client.unpackage(package_path, dest_path)
    assert wf_path == exp_path


@pytest.mark.parametrize(
    "extension, return_code, exception, match",
    [
        (".png", 0, bee_client.ClientError, "Invalid package name"),
        (".tgz", 2, bee_client.ClientError, "Unpackage failed"),
    ],
)
def test_unpackage_errors(tmp_path, mocker, extension, return_code, exception, match):
    """Regression test unpackage errors."""
    wf_name = "my_wf"
    test_dir = tmp_path / wf_name
    test_dir.mkdir()
    (test_dir / "file.txt").write_text("test file")
    package_path = tmp_path / (wf_name + extension)
    dest_path = tmp_path / "dest"
    dest_path.mkdir()
    return_value = mocker.Mock()
    return_value.return_code = return_code
    mocker.patch("subprocess.run", return_value=return_value)
    with pytest.raises(exception, match=match):
        wf_path = bee_client.unpackage(package_path, dest_path)


@pytest.mark.parametrize(
    "mock_in, exp_out",
    [
        (
            {"workflow_info_list": [
                {
                    "wf_name": "checkpoint_test",
                    "wf_id": "acd96a4ece434649abee1622c80e39e1",
                    "wf_status": "Archived/Failed",
                },
                {
                    "wf_name": "checkpoint_test",
                    "wf_id": "c34e865453cf43b1b3759c60c78c43c1",
                    "wf_status": "Archived/Failed",
                },
                {"wf_name": "checkpoint_test", "wf_id": "8df4418a6d1b42f2bda87c7a07f2c00d", "wf_status": "Archived"},
                {"wf_name": "test", "wf_id": "a5554c4138294427a9eb0a9f89215cee", "wf_status": "Archived/Failed"},
                {"wf_name": "test", "wf_id": "e50d8669595a4b05b841bc7b5336c721", "wf_status": "Archived"},
            ]},
            """Name             ID      Status
checkpoint_test  acd96a  Archived/Failed
checkpoint_test  c34e86  Archived/Failed
checkpoint_test  8df441  Archived
test             a5554c  Archived/Failed
test             e50d86  Archived
""",
        ),
        ({"workflow_info_list": []}, "There are currently no workflows.\n"),
    ],
)
def test_list_workflows(
    capsys,
    caplog,
    mocker,
    mock_in,
    exp_out,
):
    """Regression test list_workflows."""
    mocker.patch("beeflow.client.bee_client.get_wf_list", return_value=ListWorkflowsResponse.model_validate(mock_in).workflow_info_list)
    bee_client.list_workflows()
    cap = capsys.readouterr()
    assert cap.out == exp_out


@pytest.mark.parametrize(
    "wf_status, exp_out",
    [
        (
            "Running",
            """Running
task_name    task_state
-----------  ------------
cat          RUNNING
grep         PENDING
""",
        ),
        (
            "No Start",
            """No Start
cat
grep
""",
        ),
    ],
)
def test_query(mocker, capsys, wf_status, exp_out):
    """Regression test query."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "tasks_status": [("", "cat", "RUNNING", {}), ("", "grep", "PENDING", {})],
        "wf_status": wf_status, "msg": "Workflow status retrieved successfully"
    }
    mock_conn = mocker.Mock()
    mock_conn.get.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    bee_client.query(123456)
    cap = capsys.readouterr()
    assert cap.out == exp_out


def test_query_with_simple_scheduler(mocker, capsys):
    """Simple queries display task states without looking up Slurm attributes."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "tasks_status": [("", "write-check", "COMPLETED", {})],
        "wf_status": "Completed",
        "msg": "Workflow status retrieved successfully",
    }
    mock_conn = mocker.Mock()
    mock_conn.get.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    config_get = mocker.patch(
        "beeflow.common.config_driver.BeeConfig.get", return_value="Simple"
    )

    bee_client.query("workflow-id")

    assert capsys.readouterr().out == (
        "Completed\n"
        "task_name    task_state\n"
        "-----------  ------------\n"
        "write-check  COMPLETED\n"
    )
    config_get.assert_called_once_with("DEFAULT", "workload_scheduler")


@pytest.mark.parametrize(
    "wf_status, exp_out",
    [
        (
            "Running",
            """Running
task_name    task_state
-----------  ------------
cat          RUNNING
grep         PENDING
""",
        ),
        (
            "No Start",
            """No Start
cat
grep
""",
        ),
    ],
)
def test_query_without_wf_id(mocker, capsys, wf_status, exp_out):
    """Test that query returns lated workflow if no wf_id is provided"""
    fake_resp = mocker.Mock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "tasks_status": [("", "cat", "RUNNING", {}), ("", "grep", "PENDING", {})],
        "wf_status": wf_status, "msg": "Workflow status retrieved successfully"
    }
    mock_conn = mocker.Mock()
    mock_conn.get.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    bee_client.query()
    cap = capsys.readouterr()
    assert cap.out == exp_out

def test_pause(mocker):
    """Regression test pause."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = 200
    mock_conn = mocker.Mock()
    mock_conn.patch.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client.get_wf_status", return_value="Running")
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    bee_client.pause(["123456"], all_=False)
    mock_conn.patch.assert_called_once_with(
        bee_client._resource(123456), json={"option": "pause"}, timeout=10
    )


def test_resume(mocker):
    """Regression test resume."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = 200
    mock_conn = mocker.Mock()
    mock_conn.patch.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    mocker.patch("beeflow.client.bee_client.get_wf_status", return_value="Paused")
    bee_client.resume(["123456"], all_=False)
    mock_conn.patch.assert_called_once_with(
        bee_client._resource(123456),
        json={"option": "resume"},
        timeout=10,
    )


@pytest.mark.parametrize(
    "wf_status, exp_out",
    [
        ("Running", "Workflow 123456 cancelled!\n"),
        ("Paused", "Workflow 123456 cancelled!\n"),
        ("No Start", "Workflow 123456 cancelled!\n"),
        ("Intializing", "Workflow 123456 is Intializing cannot cancel.\n"),
        ("Bad Status", "Workflow 123456 is Bad Status cannot cancel.\n"),
    ],
)
def test_cancel(mocker, capsys, wf_status, exp_out):
    """Regression test cancel."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = 202
    mock_conn = mocker.Mock()
    mock_conn.delete.return_value = fake_resp
    mocker.patch("beeflow.client.bee_client._wfm_conn", return_value=mock_conn)
    mocker.patch("beeflow.client.bee_client.get_wf_status", return_value=wf_status)
    bee_client.cancel(["123456"], all_=False)
    cap = capsys.readouterr()
    assert cap.out == exp_out


@pytest.mark.parametrize(
    "function, status_code, wf_status, side_effect, exception, match",
    [
        (
            bee_client.query,
            200,
            "Running",
            ConnectionError(),
            bee_client.ClientError,
            "Could not reach WF Manager",
        ),
        (
            bee_client.pause,
            200,
            "Running",
            ConnectionError(),
            bee_client.ClientError,
            "Could not reach WF Manager",
        ),
        (
            bee_client.resume,
            200,
            "Paused",
            ConnectionError(),
            bee_client.ClientError,
            "Could not reach WF Manager",
        ),
        (
            bee_client.cancel,
            200,
            "Running",
            ConnectionError(),
            bee_client.ClientError,
            "Could not reach WF Manager",
        ),
        (
            bee_client.retry,
            200,
            "Running",
            ConnectionError(),
            bee_client.ClientError,
            "Could not reach WF Manager",
        ),
        (
            bee_client.query,
            500,
            "Running",
            None,
            bee_client.ClientError,
            "Could not successfully query workflow manager",
        ),
        (
            bee_client.pause,
            500,
            "Running",
            None,
            None,
            "WF Manager could not pause workflow 123456.\n",
        ),
        (
            bee_client.resume,
            500,
            "Paused",
            None,
            None,
            "WF Manager could not resume workflow 123456.\n",
        ),
        (
            bee_client.cancel,
            500,
            "Running",
            None,
            None,
            "WF Manager could not cancel workflow 123456.\n",
        ),
        (
            bee_client.retry,
            500,
            "Running",
            None,
            bee_client.ClientError,
            "WF Manager could not retry workflow",
        ),
    ],
)
def test_simple_req_errors(
    mocker, capsys, function, status_code, wf_status, side_effect, exception, match
):
    """Regression test errors for functions that accept wf_id and error on ConnectionError, bad status code."""
    fake_resp = mocker.Mock()
    fake_resp.status_code = status_code
    mock_conn = mocker.Mock()
    mock_conn.patch.return_value = fake_resp
    mock_conn.delete.return_value = fake_resp
    mocker.patch(
        "beeflow.client.bee_client._wfm_conn",
        return_value=mock_conn,
        side_effect=side_effect,
    )
    mocker.patch("beeflow.client.bee_client.get_wf_status", return_value=wf_status)
    
    if exception is None:
        function(["123456"], all_=False)
        cap = capsys.readouterr()
        assert cap.out == match
    else:
        with pytest.raises(exception, match=match):
            if function in [bee_client.pause, bee_client.resume, bee_client.cancel]:
                function(["123456"], all_=False)
            else:
                function("123456")


# Submit command tests
def _mock_submit_backend(mocker, tmp_path):
    """Mock the WF Manager backend for submit tests."""
    conn = mocker.patch("beeflow.client.bee_client._wfm_conn").return_value
    resp = mocker.MagicMock()
    resp.status_code = 201
    resp.json.return_value = {"wf_id": "0123456789abcdef"}
    conn.post.return_value = resp
    mocker.patch("beeflow.client.bee_client.check_short_id_collision")
    wf_dir = tmp_path / "wfdir"
    wf_dir.mkdir(exist_ok=True)
    mocker.patch(
        "beeflow.wf_manager.resources.wf_utils.get_workflow_dir",
        return_value=str(wf_dir),
    )
    return conn


def _mock_bee_parser(mocker):
    """Mock the BeeParser so no real workflow spec is needed."""
    workflow_obj = Workflow(name="test", id=bee_client.generate_workflow_id())
    mocker.patch(
        "beeflow.common.parser.BeeParser.parse_workflow",
        return_value=(workflow_obj, []),
    )
    return workflow_obj


@pytest.mark.parametrize("mode", ["file", "directory", "archive"])
@pytest.mark.parametrize("with_job", [False, True])
def test_submit_yaml_workflow(tmp_path, mocker, mode, with_job):
    """YAML workflows submit alone or with overrides through each packaging path."""
    conn = _mock_submit_backend(mocker, tmp_path)
    mocker.patch("beeflow.client.bee_client._check_workdir")
    source = tmp_path / "source"
    source.mkdir()
    spec = source / "workflow.yaml"
    spec.write_text(
        "bee_version: 1\ntasks:\n  run:\n    commands: echo {message}\n"
        "    params: {message: original}\n", encoding="utf-8",
    )
    job = source / "job.yml"
    if with_job:
        job.write_text("message: override\n", encoding="utf-8")
    explicit_job = str(job) if mode == "file" and with_job else None
    if mode == "archive":
        workflow_path = tmp_path / "source.tgz"
        with tarfile.open(workflow_path, "w:gz") as archive:
            archive.add(source, arcname="source")
    else:
        workflow_path = spec if mode == "file" else source
    bee_client.submit(workflow_path, name=None, workdir=tmp_path / "work",
                      main_cwl=None, job=explicit_job, no_start=True)
    payload = conn.post.call_args.kwargs["json"]
    assert payload["tasks"][0]["base_command"] == ["echo", "{message}"]
    assert payload["workflow"]["inputs"][0]["value"] == (
        "override" if with_job else "original"
    )
    assert (Path(payload["workflow"]["yaml"]).name if with_job
            else payload["workflow"]["yaml"]) == ("job.yml" if with_job else None)
    sent = tmp_path / "sent.tgz"
    sent.write_bytes(base64.b64decode(payload["encoded_tarball"]))
    with tarfile.open(sent) as archive:
        assert any(name.endswith("/workflow.yaml") for name in archive.getnames())


def test_yaml_detection_ambiguity_and_job_exclusion(tmp_path):
    """Workflow YAML is not job input, and Python/YAML ambiguity is explicit."""
    (tmp_path / "workflow.yaml").write_text("bee_version: 1\ntasks: {}\n", encoding="utf-8")
    assert bee_client._detect_main_cwl(tmp_path) == "workflow.yaml"
    assert bee_client._detect_job(tmp_path) is None
    (tmp_path / "job.yml").write_text("message: hi\n", encoding="utf-8")
    assert bee_client._detect_job(tmp_path) == "job.yml"
    (tmp_path / "workflow.py").write_text("# alternative spec", encoding="utf-8")
    with pytest.raises(bee_client.ClientError, match="Multiple workflow files"):
        bee_client._detect_main_cwl(tmp_path)


@pytest.mark.parametrize("option", ["--main", "--main-cwl"])
def test_submit_cli_metadata_options(tmp_path, mocker, option):
    from typer.testing import CliRunner
    submit = mocker.patch.object(bee_client, "submit", return_value="wf")
    result = CliRunner().invoke(bee_client.app, [
        "submit", str(tmp_path), option, "nested/main.py", "--format", "python", "--no-start",
    ])
    assert result.exit_code == 0, result.output
    submit.assert_called_once_with(tmp_path, None, None, "nested/main.py", None, True, "python")


@pytest.mark.parametrize("mode", ["directory", "archive"])
def test_nested_submission_metadata_and_reexecution(tmp_path, mocker, mode):
    import yaml
    conn = _mock_submit_backend(mocker, tmp_path)
    mocker.patch.object(bee_client, "_check_workdir")
    source = tmp_path / "source"
    nested = source / "nested"
    nested.mkdir(parents=True)
    spec = nested / "workflow.yaml"
    spec.write_text("bee_version: 1\ntasks: {run: {commands: echo}}\n", encoding="utf-8")
    job = nested / "job.json"
    job.write_text("{}", encoding="utf-8")
    workflow = source
    main = str(spec)
    job_arg = str(job)
    if mode == "archive":
        workflow = tmp_path / "source.tgz"
        with tarfile.open(workflow, "w:gz") as archive:
            archive.add(source, arcname="source")
        main, job_arg = "nested/workflow.yaml", "nested/job.json"
    bee_client.submit(workflow, workdir=tmp_path / "work", main_cwl=main, job=job_arg,
                      no_start=True)
    metadata_path = tmp_path / "wfdir/submit_command_args.yaml"
    metadata = yaml.safe_load(metadata_path.read_text())
    assert metadata["spec_file"] == metadata["main_cwl"] == "nested/workflow.yaml"
    assert metadata["job_file"] == metadata["yaml"] == "nested/job.json"
    assert metadata["format_name"] == "yaml"
    assert conn.post.call_args.kwargs["json"]["workflow"]["format_name"] == "yaml"
    archived = tmp_path / "renamed.tgz"
    with tarfile.open(archived, "w:gz") as archive:
        archive.add(source, arcname="original-id/cwl_files")
        archive.add(metadata_path, arcname="original-id/submit_command_args.yaml")
    mocker.patch.object(bee_client, "archive_path", return_value=str(tmp_path))
    bee_client.reexecute("again", archived.stem, tmp_path / "work", no_start=True)
    assert conn.post.call_count == 2
    assert yaml.safe_load(metadata_path.read_text())["spec_file"] == "nested/workflow.yaml"


def test_reexecute_honors_saved_format(tmp_path, mocker):
    archived = tmp_path / "original"
    resources = archived / "cwl_files"
    resources.mkdir(parents=True)
    (resources / "workflow.unknown").write_text("custom workflow", encoding="utf-8")
    (archived / "submit_command_args.yaml").write_text(
        "spec_file: workflow.unknown\nformat_name: custom\n", encoding="utf-8",
    )
    filename = tmp_path / "renamed.tgz"
    with tarfile.open(filename, "w:gz") as archive:
        archive.add(archived, arcname="original")
    submit = mocker.patch.object(bee_client, "submit", return_value="new-id")
    mocker.patch.object(bee_client, "archive_path", return_value=str(tmp_path))
    assert bee_client.reexecute("again", filename.stem, tmp_path, no_start=True) == "new-id"
    assert submit.call_args.kwargs["format_name"] == "custom"
    assert submit.call_args.kwargs["job"] is None


def test_direct_file_metadata_uses_copied_job_location(tmp_path, mocker):
    import yaml
    _mock_submit_backend(mocker, tmp_path)
    mocker.patch.object(bee_client, "_check_workdir")
    source = tmp_path / "source"
    inputs = source / "nested"
    inputs.mkdir(parents=True)
    spec = source / "workflow.yaml"
    spec.write_text("bee_version: 1\ntasks: {run: {commands: echo}}\n", encoding="utf-8")
    job = inputs / "job.json"
    job.write_text("{}", encoding="utf-8")
    bee_client.submit(spec, workdir=tmp_path / "work", job=str(job), no_start=True)
    metadata = yaml.safe_load((tmp_path / "wfdir/submit_command_args.yaml").read_text())
    assert metadata["spec_file"] == "workflow.yaml"
    assert metadata["job_file"] == "job.json"  # Direct files bundle the copied job at the root.


def test_yaml_detection_preserves_unsupported_version(tmp_path):
    """Bad workflow versions must reach schema validation, not become job inputs."""
    (tmp_path / "workflow.yml").write_text("bee_version: 99\n", encoding="utf-8")
    assert bee_client._detect_main_cwl(tmp_path) == "workflow.yml"
    assert bee_client._detect_job(tmp_path) is None


@pytest.mark.parametrize("mode", ["file", "directory", "archive", "reexecute", "override"])
def test_installed_format_submission(tmp_path, mocker, mode):
    """Installed adapters work through packaging, parsing and archived reexecution."""
    conn = _mock_submit_backend(mocker, tmp_path)
    mocker.patch("beeflow.client.bee_client._check_workdir")
    source = tmp_path / "source"
    source.mkdir()
    spec = source / "workflow.toy"
    spec.write_text("custom workflow definition", encoding="utf-8")

    def parse(workflow_id, name, path, **kwargs):
        assert Path(path).read_text() == "custom workflow definition"
        return Workflow(id=workflow_id, name=name), [
            Task(name="custom", base_command=["echo", "extension"], workflow_id=workflow_id)
        ]

    point = mocker.Mock()
    point.name = "toy"
    point.load.return_value = WorkflowFormat("toy", (".toy",), parse)
    mocker.patch("beeflow.common.parser.formats.entry_points", return_value=[point])
    workdir = tmp_path / "work"
    workdir.mkdir()
    if mode == "reexecute":
        archived = tmp_path / "old-run"
        files = archived / "cwl_files"
        files.mkdir(parents=True)
        (files / spec.name).write_text(spec.read_text(), encoding="utf-8")
        (archived / "submit_command_args.yaml").write_text(
            "main_cwl: workflow.toy\nyaml: ''\n", encoding="utf-8",
        )
        archive_path = tmp_path / "old-run.tgz"
        with tarfile.open(archive_path, "w:gz") as archive:
            archive.add(archived, arcname="old-run")
        mocker.patch.object(bee_client, "archive_path", return_value=str(tmp_path))
        bee_client.reexecute("again", archive_path.stem, workdir, no_start=True)
    else:
        path = spec if mode in ("file", "override") else source
        if mode == "override":
            path = spec.rename(source / "workflow.unknown")
        if mode == "archive":
            path = tmp_path / "source.tgz"
            with tarfile.open(path, "w:gz") as archive:
                archive.add(source, arcname="source")
        bee_client.submit(path, name=None, workdir=workdir, main_cwl=None,
                          job=None, no_start=True, format_name="toy" if mode == "override" else None)
    assert conn.post.call_args.kwargs["json"]["tasks"][0]["name"] == "custom"


def test_direct_cwl_bundles_neighbors_and_job(tmp_path, mocker):
    """The optional CWL adapter preserves linked tools and legacy job detection."""
    conn = _mock_submit_backend(mocker, tmp_path)
    mocker.patch("beeflow.client.bee_client._check_workdir")
    source = tmp_path / "source"
    source.mkdir()
    spec = source / "workflow.cwl"
    spec.write_text(
        "cwlVersion: v1.0\nclass: Workflow\ninputs: {message: string}\n"
        "outputs: {text: {type: File, outputSource: run/out}}\n"
        "steps:\n  run:\n    run: tool.cwl\n    in: {message: message}\n    out: [out]\n",
        encoding="utf-8",
    )
    (source / "tool.cwl").write_text(
        "cwlVersion: v1.0\nclass: CommandLineTool\nbaseCommand: echo\n"
        "inputs: {message: {type: string, inputBinding: {position: 1}}}\n"
        "outputs: {out: {type: File, outputBinding: {glob: message.txt}}}\n"
        "stdout: message.txt\n", encoding="utf-8",
    )
    (source / "input.yml").write_text("message: legacy\n", encoding="utf-8")
    bee_client.submit(spec, name=None, workdir=tmp_path / "work", main_cwl=None,
                      job=None, no_start=True)
    payload = conn.post.call_args.kwargs["json"]
    assert payload["workflow"]["inputs"][0]["value"] == "legacy"
    assert len(payload["tasks"]) == 1
    sent = tmp_path / "sent.tgz"
    sent.write_bytes(base64.b64decode(payload["encoded_tarball"]))
    with tarfile.open(sent) as archive:
        names = archive.getnames()
        assert "workflow/tool.cwl" in names
        assert "workflow/input.yml" in names


def test_submit_yaml_reports_parser_error(tmp_path, mocker):
    """Schema errors become normal client errors before any backend request."""
    conn = _mock_submit_backend(mocker, tmp_path)
    mocker.patch("beeflow.client.bee_client._check_workdir")
    spec = tmp_path / "workflow.yaml"
    spec.write_text("bee_version: 2\n", encoding="utf-8")
    with pytest.raises(bee_client.ClientError, match="bee_version"):
        bee_client.submit(spec, name=None, workdir=tmp_path / "work", main_cwl=None,
                          job=None, no_start=True)
    conn.post.assert_not_called()


def test_submit_explicit_yaml_selection(tmp_path, mocker):
    """Explicit main-file selection resolves mixed Python/YAML directory ambiguity."""
    conn = _mock_submit_backend(mocker, tmp_path)
    mocker.patch("beeflow.client.bee_client._check_workdir")
    source = tmp_path / "source"
    source.mkdir()
    (source / "workflow.py").write_text("raise RuntimeError('not selected')\n", encoding="utf-8")
    spec = source / "workflow.yml"
    spec.write_text("bee_version: 1\ntasks: {run: {commands: echo}}\n", encoding="utf-8")
    bee_client.submit(source, name=None, workdir=tmp_path / "work", main_cwl=str(spec),
                      job=None, no_start=True)
    assert conn.post.call_args.kwargs["json"]["tasks"][0]["name"] == "run"


def test_yaml_workflow_cannot_be_job_file(tmp_path):
    """An explicitly supplied workflow cannot be mistaken for value overrides."""
    spec = tmp_path / "workflow.yaml"
    spec.write_text("bee_version: 1\ntasks: {run: {commands: echo}}\n", encoding="utf-8")
    other = tmp_path / "other.yaml"
    other.write_text(spec.read_text(), encoding="utf-8")
    with pytest.raises(bee_client.ClientError, match="cannot be used as a job"):
        bee_client._package_workflow(spec, "workflow", None, str(other))


def test_spec_job_filename_collision(tmp_path):
    """Packaging must not overwrite a spec with an identically named override file."""
    spec = tmp_path / "workflow.yaml"
    spec.write_text("bee_version: 1\ntasks: {run: {commands: echo}}\n", encoding="utf-8")
    with pytest.raises(bee_client.ClientError, match="different filenames"):
        bee_client._package_workflow(spec, "workflow", None, str(spec))


def test_submit_py_spec_defaults(tmp_path, mocker, monkeypatch):
    """Test that a .py spec submits with only the workflow path."""
    conn = _mock_submit_backend(mocker, tmp_path)
    _mock_bee_parser(mocker)
    # The real workdir guard rejects pytest's tmp_path-based home directory
    mocker.patch("beeflow.client.bee_client._check_workdir")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".beeflow").mkdir()
    monkeypatch.chdir(tmp_path)
    spec = tmp_path / "workflow.py"
    spec.write_text("# minimal spec", encoding="utf-8")

    # Pass the typer options explicitly since typer.Option objects are truthy
    wf_id = bee_client.submit(
        spec, name=None, workdir=None, main_cwl=None, job=None, no_start=False
    )

    assert wf_id == "0123456789abcdef"
    payload = conn.post.call_args.kwargs["json"]
    assert payload["wf_name"] == "workflow"
    # The default workdir lives under ~/.beeflow and is created on demand
    workdir = tmp_path / ".beeflow" / "workflows" / "workflow"
    assert payload["wf_workdir"] == str(workdir)
    assert workdir.is_dir()
    assert payload["wf_filename"] == "workflow.tgz"
    # The tarball sent to the WF Manager contains just the specification
    tar_path = tmp_path / "sent.tgz"
    tar_path.write_bytes(base64.b64decode(payload["encoded_tarball"]))
    with tarfile.open(tar_path) as archive:
        assert "workflow/workflow.py" in archive.getnames()
    # The submit arguments were recorded for reexecute
    assert (tmp_path / "wfdir" / "submit_command_args.yaml").is_file()


def test_submit_workdir_fallback_without_beeflow_dir(tmp_path, mocker, monkeypatch):
    """Test that the workdir falls back to ./bee-workflows when needed."""
    conn = _mock_submit_backend(mocker, tmp_path)
    _mock_bee_parser(mocker)
    # The real workdir guard rejects pytest's tmp_path-based home directory
    mocker.patch("beeflow.client.bee_client._check_workdir")
    monkeypatch.setenv("HOME", str(tmp_path))  # no ~/.beeflow here
    monkeypatch.chdir(tmp_path)
    spec = tmp_path / "myworkflow.py"
    spec.write_text("# minimal spec", encoding="utf-8")

    bee_client.submit(
        spec, name=None, workdir=None, main_cwl=None, job=None, no_start=False
    )

    payload = conn.post.call_args.kwargs["json"]
    assert payload["wf_workdir"] == str(tmp_path / "bee-workflows" / "myworkflow")


def test_submit_explicit_name_and_no_start(tmp_path, mocker, monkeypatch):
    """Test the --name and --no-start options."""
    conn = _mock_submit_backend(mocker, tmp_path)
    _mock_bee_parser(mocker)
    # The real workdir guard rejects pytest's tmp_path-based home directory
    mocker.patch("beeflow.client.bee_client._check_workdir")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".beeflow").mkdir()
    monkeypatch.chdir(tmp_path)
    spec = tmp_path / "workflow.py"
    spec.write_text("# minimal spec", encoding="utf-8")

    bee_client.submit(
        spec, name="custom-name", workdir=None, main_cwl=None, job=None, no_start=True
    )

    payload = conn.post.call_args.kwargs["json"]
    assert payload["wf_name"] == "custom-name"
    assert payload["no_start"] is True
    assert (tmp_path / ".beeflow" / "workflows" / "custom-name").is_dir()


def test_submit_rejects_tmp_workdir(tmp_path, mocker, monkeypatch):
    """Test that a workdir in /tmp is rejected."""
    _mock_submit_backend(mocker, tmp_path)
    _mock_bee_parser(mocker)
    monkeypatch.chdir(tmp_path)
    spec = tmp_path / "workflow.py"
    spec.write_text("# minimal spec", encoding="utf-8")

    with pytest.raises(bee_client.ClientError, match="cannot be in"):
        bee_client.submit(
            spec, name=None, workdir=Path("/tmp/some-dir"), main_cwl=None,
            job=None, no_start=False
        )


@pytest.mark.parametrize("workdir", ["/tmp", "/tmp/bee-workflow", "/var/tmp/bee-workflow"])
def test_check_workdir_rejects_temporary_paths(workdir):
    """Reject temporary paths, including symlinked macOS /tmp and /var/tmp."""
    with pytest.raises(bee_client.ClientError, match="cannot be in"):
        bee_client._check_workdir(workdir)


def test_check_workdir_rejects_symlink_to_tmp(tmp_path):
    """Resolve an arbitrary symlink before checking temporary directory ancestry."""
    link = tmp_path / "temporary-link"
    link.symlink_to("/tmp", target_is_directory=True)
    with pytest.raises(bee_client.ClientError, match="cannot be in"):
        bee_client._check_workdir(link / "workflow")


@pytest.mark.parametrize("workdir", ["/opt/bee/workflows", "/tmp-other/workflow"])
def test_check_workdir_allows_non_temporary_paths(workdir):
    """Compare path components rather than rejecting a shared string prefix."""
    bee_client._check_workdir(workdir)


def test_submit_dir_autodetects_cwl(tmp_path, mocker, monkeypatch):
    """Test that submitting a directory auto-detects the main CWL file."""
    conn = _mock_submit_backend(mocker, tmp_path)
    workflow_obj = Workflow(name="test", id=bee_client.generate_workflow_id())
    parse_mock = mocker.patch(
        "beeflow.common.parser.CwlParser.parse_workflow",
        return_value=(workflow_obj, []),
    )
    # The real workdir guard rejects pytest's tmp_path-based home directory
    mocker.patch("beeflow.client.bee_client._check_workdir")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".beeflow").mkdir()
    monkeypatch.chdir(tmp_path)
    wf_dir = tmp_path / "mycwlwf"
    wf_dir.mkdir()
    (wf_dir / "main.cwl").write_text("# cwl", encoding="utf-8")

    bee_client.submit(
        wf_dir, name=None, workdir=None, main_cwl=None, job=None, no_start=False
    )

    payload = conn.post.call_args.kwargs["json"]
    assert payload["wf_name"] == "mycwlwf"
    # Parsed with the CWL parser and no job input file
    assert str(parse_mock.call_args.args[2]).endswith("main.cwl")
    assert parse_mock.call_args.kwargs["job"] is None


def test_detect_main_cwl_multiple_errors(tmp_path):
    """Test that multiple workflow files give a clear error."""
    (tmp_path / "workflow.py").write_text("# one", encoding="utf-8")
    (tmp_path / "other.py").write_text("# two", encoding="utf-8")
    with pytest.raises(bee_client.ClientError, match="--main-cwl"):
        bee_client._detect_main_cwl(tmp_path)  # pylint: disable=W0212


def test_detect_main_cwl_missing_errors(tmp_path):
    """Test that a missing workflow file gives a clear error."""
    with pytest.raises(bee_client.ClientError, match="--main-cwl"):
        bee_client._detect_main_cwl(tmp_path)  # pylint: disable=W0212


def test_detect_job_none(tmp_path):
    """Test that job detection returns None when there is no job file."""
    assert bee_client._detect_job(tmp_path) is None  # pylint: disable=W0212


def test_detect_job_multiple_errors(tmp_path):
    """Test that multiple job input files give a clear error."""
    (tmp_path / "input.yml").write_text("# one", encoding="utf-8")
    (tmp_path / "other.yaml").write_text("# two", encoding="utf-8")
    with pytest.raises(bee_client.ClientError, match="--job"):
        bee_client._detect_job(tmp_path)  # pylint: disable=W0212
