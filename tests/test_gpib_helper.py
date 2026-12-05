"""
Tests for the USB helper functions. pyusb is replaced by mocks, so no hardware is needed.
"""

import errno
from unittest import mock

import pytest
import usb.util
from usb.core import USBError

from ug_gpib import gpib_helper


def _interface(interface_class: int) -> mock.Mock:
    """A USB interface descriptor"""
    return mock.Mock(bInterfaceClass=interface_class, bInterfaceSubClass=0xFF, bInterfaceProtocol=0xFF)


def _endpoint(direction: int) -> mock.Mock:
    """A USB endpoint, that has nothing to read"""
    endpoint = mock.Mock(bEndpointAddress=direction | 0x01)
    endpoint.read.side_effect = USBError("Operation timed out", errno=errno.ETIMEDOUT)
    return endpoint


@pytest.mark.parametrize(
    "configurations, expected",
    [
        ([[_interface(0xFF)]], True),
        ([[_interface(0x02)], [_interface(0xFF)]], True),
        ([[_interface(0x02)]], False),
        ([], False),
    ],
    ids=["vendor specific", "second configuration", "other class", "no configuration"],
)
def test_device_matcher(configurations: list[list[mock.Mock]], expected: bool) -> None:
    """Only devices with a vendor specific interface are matched"""
    assert gpib_helper._device_matcher(configurations) is expected  # pylint: disable=protected-access


def test_get_usb_devices() -> None:
    """The devices are searched by vendor and product id"""
    devices = iter([mock.sentinel.device])
    with mock.patch("usb.core.find", return_value=devices) as find:
        assert gpib_helper.get_usb_devices(0x1234, 0x5678) is devices
    find.assert_called_once_with(
        idVendor=0x1234,
        idProduct=0x5678,
        custom_match=gpib_helper._device_matcher,  # pylint: disable=protected-access
        find_all=True,
    )


@pytest.mark.parametrize("configured", [True, False], ids=["configured", "unconfigured"])
def test_get_usb_endpoints(configured: bool) -> None:
    """The endpoints are found and the read endpoint is flushed"""
    read_ep, write_ep = _endpoint(usb.util.ENDPOINT_IN), _endpoint(usb.util.ENDPOINT_OUT)
    configuration = {(0, 0): [write_ep, read_ep]}
    device = mock.Mock()
    device.get_active_configuration.side_effect = [configuration] if configured else [None, configuration]

    assert gpib_helper.get_usb_endpoints(device) == (read_ep, write_ep)
    # The configuration must only be set, if there is none, because it resets the device
    assert device.set_configuration.called is not configured
    read_ep.read.assert_called_once()


def test_get_usb_endpoints_flush() -> None:
    """Stale data is read from the read endpoint until there is nothing left"""
    read_ep, write_ep = _endpoint(usb.util.ENDPOINT_IN), _endpoint(usb.util.ENDPOINT_OUT)
    read_ep.read.side_effect = [b"stale", b"data", USBError("Operation timed out", errno=errno.ETIMEDOUT)]
    device = mock.Mock()
    device.get_active_configuration.return_value = {(0, 0): [read_ep, write_ep]}

    assert gpib_helper.get_usb_endpoints(device) == (read_ep, write_ep)
    assert read_ep.read.call_count == 3


def test_get_usb_endpoints_error() -> None:
    """Errors other than timeouts are passed on"""
    read_ep, write_ep = _endpoint(usb.util.ENDPOINT_IN), _endpoint(usb.util.ENDPOINT_OUT)
    read_ep.read.side_effect = USBError("No such device", errno=errno.ENODEV)
    device = mock.Mock()
    device.get_active_configuration.return_value = {(0, 0): [read_ep, write_ep]}

    with pytest.raises(USBError):
        gpib_helper.get_usb_endpoints(device)
