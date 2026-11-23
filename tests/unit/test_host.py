import os

from subako_function_sdk._host import BoundedWriter


def test_a_write_the_worker_refuses_counts_as_the_limit_reached() -> None:
    read_end, write_end = os.pipe()
    os.close(read_end)
    writer = BoundedWriter(write_end)
    try:
        assert writer.write(b"refused") == len(b"refused")
        assert writer.write(b"and after") == len(b"and after")
    finally:
        os.close(write_end)
