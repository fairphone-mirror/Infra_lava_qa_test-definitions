#!/bin/sh -x
# shellcheck disable=SC2154
# shellcheck disable=SC1091

. ../../lib/sh-test-lib
. ../../lib/android-test-lib

if echo "$ANDROID_VERSION" | grep aosp-master ; then
    JDK="openjdk-9-jre-headless"
else
    JDK="openjdk-8-jre-headless"
fi
PKG_DEPS="--no-install-recommends usbutils curl wget zip xz-utils python-lxml python-setuptools python-pexpect aapt lib32z1-dev libc6-dev-i386 lib32gcc1 libc6:i386 libstdc++6:i386 libgcc1:i386 zlib1g:i386 libncurses5:i386 python-dev python-protobuf protobuf-compiler python-virtualenv python-pip python-pexpect"

dist_name
case "${dist}" in
    ubuntu)
        dpkg --add-architecture i386
        apt-get update -q
        install_deps "${PKG_DEPS} ${JDK}"
        ;;
    *)
        error_msg "Please use Ubuntu for CTS or VTS test."
        ;;
esac

if [ "${SKIP_INSTALL_ADB}" != true ]; then
    install_latest_adb
fi
initialize_adb
if [ "${SKIP_ADB_ROOT}" != true ]; then
    adb_root
fi
