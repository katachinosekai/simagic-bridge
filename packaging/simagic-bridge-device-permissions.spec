Name:           simagic-bridge-device-permissions
Version:        1
Release:        1%{?dist}
Summary:        Local device permissions for Simagic Bridge
License:        LicenseRef-Simagic-Bridge
URL:            https://github.com/katachinosekai/simagic-bridge
BuildArch:      noarch
Source0:        72-simagic-bridge-alpha.rules
Source1:        72-simagic-bridge-uinput.rules
Requires(post): /usr/bin/udevadm
Requires(postun): /usr/bin/udevadm

%description
Udev rules for access to supported original SIMAGIC Alpha wheels and
uinput by the active local desktop session.

%install
install -d %{buildroot}%{_prefix}/lib/udev/rules.d
install -p -m 0644 %{SOURCE0} %{SOURCE1} %{buildroot}%{_prefix}/lib/udev/rules.d/

%post
/usr/bin/udevadm control --reload-rules >/dev/null 2>&1 || :

%postun
/usr/bin/udevadm control --reload-rules >/dev/null 2>&1 || :

%files
%{_prefix}/lib/udev/rules.d/72-simagic-bridge-alpha.rules
%{_prefix}/lib/udev/rules.d/72-simagic-bridge-uinput.rules

%changelog
* Wed Dec 23 2026 Simagic Bridge <simagic-bridge@example.invalid> - 1-1
- Package the device access rules for first-run setup.
