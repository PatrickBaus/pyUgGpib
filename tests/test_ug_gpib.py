"""
Tests for the UGPlus driver. The USB adapter is replaced by a simulation, that answers each command with a canned
packet, so no hardware is needed.
"""

import errno
from collections.abc import Callable, Iterator
from unittest import mock

import pytest
from usb.core import USBError

from ug_gpib import UGPlusGpib
from ug_gpib.ug_gpib import UgPlusCommands

DEFAULT_SERIES = 2654079
SERIES_BYTES = DEFAULT_SERIES.to_bytes(3, byteorder="big")


def _packet(command: UgPlusCommands, payload: bytes, extra: bytes = b"") -> bytes:
    """
    Build a packet as sent by the adapter. The length field covers the header and the payload. Firmware 1.0 sometimes
    sends extra bytes, which are not included in the length.
    """
    return bytes([command, len(payload) + 2]) + payload + extra


class FakeAdapter:  # pylint: disable=too-many-instance-attributes
    """Simulates the endpoints of a UGPlus adapter."""

    def __init__(self, series: int = DEFAULT_SERIES, firmware: tuple[int, int] = (1, 0)) -> None:
        self.series = series
        self.firmware = firmware
        self.written: list[list[int]] = []
        self.read_buffer = bytearray()
        # A response, that replaces the canned one for the next command
        self.next_reply: bytes | None = None
        self.read_error: USBError | None = None
        self.wMaxPacketSize = 64  # pylint: disable=invalid-name  # Name used by pyusb

    def _reply(self, command: int, payload: bytes) -> bytes:  # pylint: disable=too-many-return-statements
        """The canned reply to a command."""
        quirky = self.firmware == (1, 0)
        match command:
            case UgPlusCommands.GET_SERIES:
                return _packet(UgPlusCommands.GET_SERIES, bytes([1]) + self.series.to_bytes(3, byteorder="big"))
            case UgPlusCommands.GET_FIRMWARE_VERSION:
                return _packet(UgPlusCommands.GET_FIRMWARE_VERSION, bytes(self.firmware))
            case UgPlusCommands.GET_MANUFACTURER_ID:
                return _packet(UgPlusCommands.GET_MANUFACTURER_ID, b"LQE", extra=b"X" if quirky else b"")
            case UgPlusCommands.DISCOVER_GPIB_DEVICES:
                return _packet(
                    UgPlusCommands.DISCOVER_GPIB_DEVICES, bytes([9, 22, 0x7F]), extra=b"X" if quirky else b""
                )
            case UgPlusCommands.READ:
                return _packet(UgPlusCommands.READ, bytes([payload[0], 0x01]) + b"HP3478A\n")
            case _:
                # WRITE and RESET have no reply
                return b""

    def write(self, data: list[int], timeout: float | None) -> None:  # pylint: disable=unused-argument
        """The write endpoint"""
        self.written.append(list(data))
        if self.next_reply is not None:
            self.read_buffer += self.next_reply
            self.next_reply = None
        else:
            self.read_buffer += self._reply(data[0], bytes(data[2:]))

    def read(self, size_or_buffer: int, timeout: float | None) -> bytes:  # pylint: disable=unused-argument
        """The read endpoint"""
        if self.read_error is not None:
            raise self.read_error
        if not self.read_buffer:
            raise USBError("Operation timed out", errno=errno.ETIMEDOUT)
        data = bytes(self.read_buffer[:size_or_buffer])
        del self.read_buffer[:size_or_buffer]
        return data


def _connect(*adapters: FakeAdapter, series: int = DEFAULT_SERIES) -> UGPlusGpib:
    """Create a driver, that finds the simulated adapters on the bus."""
    with (
        mock.patch("ug_gpib.ug_gpib.get_usb_devices", return_value=iter(adapters)),
        mock.patch("ug_gpib.ug_gpib.get_usb_endpoints", side_effect=lambda adapter: (adapter, adapter)),
    ):
        return UGPlusGpib(device_series=series, timeout=1)


@pytest.fixture(name="adapter", params=[(1, 0), (1, 1)], ids=["firmware 1.0", "firmware 1.1"])
def fixture_adapter(request: pytest.FixtureRequest) -> FakeAdapter:
    """A simulated adapter with and without the firmware bugs."""
    return FakeAdapter(firmware=request.param)


@pytest.fixture(name="gpib")
def fixture_gpib(adapter: FakeAdapter) -> Iterator[UGPlusGpib]:
    """A driver connected to the simulated adapter."""
    gpib = _connect(adapter)
    adapter.written.clear()
    yield gpib
    # There must be no leftover data from a previous command
    assert not adapter.read_buffer


def test_connect(adapter: FakeAdapter) -> None:
    """The driver queries the series number and the firmware version of the adapter"""
    _connect(adapter)
    assert adapter.written == [[UgPlusCommands.GET_SERIES, 2], [UgPlusCommands.GET_FIRMWARE_VERSION, 2]]


def test_connect_skips_other_adapters() -> None:
    """Only the adapter with the requested series number is used"""
    other, wanted = FakeAdapter(series=1), FakeAdapter()
    gpib = _connect(other, wanted)
    assert gpib.read_ep is wanted
    assert gpib.write_ep is wanted
    assert len(other.written) == 1


def test_connect_no_adapter() -> None:
    """A missing adapter is an error"""
    with pytest.raises(ValueError, match="not found"):
        _connect(FakeAdapter(series=1))


def test_version(gpib: UGPlusGpib, adapter: FakeAdapter) -> None:
    """The firmware version"""
    assert gpib.version() == adapter.firmware


def test_series_number(gpib: UGPlusGpib) -> None:
    """The model and series number"""
    assert gpib.get_series_number() == (1, DEFAULT_SERIES)


def test_manufacturer_id(gpib: UGPlusGpib) -> None:
    """The manufacturer id, firmware 1.0 sends an extra byte"""
    assert gpib.get_manufacturer_id() == "LQE"


def test_gpib_devices(gpib: UGPlusGpib) -> None:
    """The addresses of the devices on the bus, firmware 1.0 sends an extra byte"""
    assert gpib.get_gpib_devices() == (9, 22)


def test_write(gpib: UGPlusGpib, adapter: FakeAdapter) -> None:
    """A write is sent with the address of the device"""
    gpib.write(9, b"*IDN?\n")
    assert adapter.written == [[UgPlusCommands.WRITE, 10, 9, 0x0F, *b"*IDN?\n"]]


def test_reset(gpib: UGPlusGpib, adapter: FakeAdapter) -> None:
    """Reset the adapter"""
    gpib.reset()
    assert adapter.written == [[UgPlusCommands.RESET, 2]]


def test_read(gpib: UGPlusGpib, adapter: FakeAdapter) -> None:
    """A read returns the data without the header"""
    assert gpib.read(9) == b"HP3478A\n"
    assert adapter.written == [[UgPlusCommands.READ, 4, 9, 0x0F]]


def test_read_long_reply(gpib: UGPlusGpib, adapter: FakeAdapter) -> None:
    """A reply, that is longer than a USB packet"""
    payload = bytes(range(32, 32 + 100))
    adapter.next_reply = _packet(UgPlusCommands.READ, bytes([9, 0x01]) + payload)
    assert gpib.read(9) == payload


def test_read_no_device() -> None:
    """Without a device at the address, firmware 1.0 sends an error code and an extra byte"""
    adapter = FakeAdapter(firmware=(1, 0))
    gpib = _connect(adapter)
    adapter.next_reply = _packet(UgPlusCommands.READ, bytes([9]), extra=bytes([0x0A, 0x50]))
    with pytest.raises(OSError, match="address 9"):
        gpib.read(9)


def test_read_error_clears_buffer() -> None:
    """Data left in the buffer after an error is discarded"""
    adapter = FakeAdapter(firmware=(1, 1))
    gpib = _connect(adapter)
    adapter.next_reply = _packet(UgPlusCommands.READ, bytes([9, 0x0A])) + b"garbage"
    with pytest.raises(OSError, match="address 9"):
        gpib.read(9)
    adapter.read_buffer.clear()
    assert gpib.read(9) == b"HP3478A\n"


def test_read_timeout(gpib: UGPlusGpib, adapter: FakeAdapter) -> None:
    """A timeout returns None"""
    adapter.next_reply = b""
    assert gpib.read(9) is None


def test_read_usb_error(gpib: UGPlusGpib, adapter: FakeAdapter) -> None:
    """Other USB errors are passed on"""
    adapter.read_error = USBError("No such device", errno=errno.ENODEV)
    with pytest.raises(USBError):
        gpib.read(9)
    adapter.read_buffer.clear()


@pytest.mark.parametrize("reply", [b"\x33", b"\xab"], ids=["wrong command", "unknown command"])
@pytest.mark.parametrize(
    "query",
    [UGPlusGpib.version, UGPlusGpib.get_series_number, UGPlusGpib.get_manufacturer_id, UGPlusGpib.get_gpib_devices],
)
def test_garbage_reply(
    gpib: UGPlusGpib, adapter: FakeAdapter, reply: bytes, query: Callable[[UGPlusGpib], object]
) -> None:
    """A reply to the wrong command is an error"""
    adapter.next_reply = reply
    with pytest.raises(ValueError, match="No reply"):
        query(gpib)


def test_read_garbage_reply(gpib: UGPlusGpib, adapter: FakeAdapter) -> None:
    """A read, that gets a reply to the wrong command, returns None"""
    adapter.next_reply = b"\x00"
    assert gpib.read(9) is None
