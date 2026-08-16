# app.core.utils.rembg_import.py
"""
переделываем
"""

import os
from typing import Optional, Type

from loguru import logger

logger.info("before import onnxruntime modules")
import onnxruntime as ort  # NOQA: F401, E402

logger.info("before import rembg modules")
# строка ниже - продублировать в DockerFile - прогрев кэша на этапе сборки контейнера
from rembg.sessions import (  # NOQA: F401, E402
    BaseSession,  # NOQA: F401, E402
    SiluetaSession as SiluetaSession1,  # NOQA: F401, E402
    U2netSession as U2netSession1,  # noqa: F401
)  # NOQA: F401, E402

logger.info("after import rembg modules")


class RembgSession:
    @classmethod
    def download_models(cls, *args, **kwargs):
        """
        Fuck Download the pre-trained model file.
        Use local only
        Returns:
            str: The path to the downloaded model file.
        """
        fname = f"{cls.name()}.onnx"
        result = os.path.join(cls.u2net_home(*args, **kwargs), fname)
        return result


class SiluetaSession(RembgSession, SiluetaSession1):
    pass


class U2netSession(RembgSession, U2netSession1):
    pass


def new_session(
    model_name: str = "u2net",
    *args,
    sess_opts: Optional[ort.SessionOptions] = None,
    **kwargs,
) -> BaseSession:
    """
    Create a new session object based on the specified model name.

    This function searches for the session class based on the model name in the 'sessions_class' list.
    It then creates an instance of the session class with the provided arguments.
    If not provided, the 'sess_opts' object is created using the 'ort.SessionOptions()' constructor.
    If the 'OMP_NUM_THREADS' environment variable is set,
    the 'inter_op_num_threads' and 'intra_op_num_threads' options of 'sess_opts'
    are set to its value if they are using the default value of 0.

    Parameters:
        model_name (str): The name of the model.
        sess_opts (Optional[ort.SessionOptions]): The ONNX runtime session options. If not provided, a new instance is created.
        *args: Additional positional arguments.
        **kwargs: Additional keyword arguments.

    Raises:
        ValueError: If no session class with the given `model_name` is found.

    Returns:
        BaseSession: The created session object.
    """

    sessions: dict = {}
    sessions[U2netSession.name()] = U2netSession
    sessions[SiluetaSession.name()] = SiluetaSession
    # sessions_names = list(sessions.keys())
    sessions_class = list(sessions.values())

    session_class: Optional[Type[BaseSession]] = None

    for sc in sessions_class:
        if sc.name() == model_name:
            session_class = sc
            break
    else:
        session_class = U2netSession

    if session_class is None:
        raise ValueError(f"No session class found for model '{model_name}'")

    if sess_opts is None:
        sess_opts = ort.SessionOptions()
    sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

    if "OMP_NUM_THREADS" in os.environ:
        threads = int(os.environ["OMP_NUM_THREADS"]) or 4
        if sess_opts.inter_op_num_threads == 0:
            sess_opts.inter_op_num_threads = threads
        if sess_opts.intra_op_num_threads == 0:
            sess_opts.intra_op_num_threads = threads

    return session_class(model_name, sess_opts, *args, **kwargs)


_rembg_remove = None
_rembg_new_session = None


def get_remove():
    global _rembg_remove
    if _rembg_remove is None:
        from rembg import remove  # NOQA: F401

        _rembg_remove = remove
    return _rembg_remove


def get_new_session():
    global _rembg_new_session
    if _rembg_new_session is None:
        from rembg import new_session  # noqa: F401

        _rembg_new_session = new_session
    return _rembg_new_session
