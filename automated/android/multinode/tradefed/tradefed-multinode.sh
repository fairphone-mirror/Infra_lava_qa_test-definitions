#!/bin/sh -ex

# shellcheck disable=SC1091
. ../../../lib/sh-test-lib
# shellcheck disable=SC1091
. ../../../lib/android-test-lib

export PATH=$PWD/platform-tools:$PATH
TIMEOUT="300"
DEVICE_WORKER_MAPPING_FILE=""
TEST_URL="http://testdata.validation.linaro.org/cts/android-cts-7.1_r1.zip"
TEST_PARAMS="run cts -m CtsBionicTestCases --disable-reboot --skip-preconditions --skip-device-info"
TEST_RETRY_PARAMS="run cts --disable-reboot --skip-preconditions --skip-device-info"
MAX_RETRIES="10"
RETRIES_IF_UNCHANGED="3"
TEST_PATH="android-cts"
STATE_CHECK_FREQUENCY="60"
RESULT_FORMAT="aggregated"
RESULT_FILE="$(pwd)/output/result.txt"
export RESULT_FILE
# the default number of failed test cases to be printed
FAILURES_PRINTED="0"
# WIFI AP SSID
AP_SSID=""
# WIFI AP KEY
AP_KEY=""

usage() {
    echo "Usage: $0 [-o timeout] [ -m deviceWorkerMappingFile] [-c cts_url] [-t test_params] [-u test_retry_params] [-i max_retries] [-i retries_if_unchanged] [-p test_path] [-s state_check_frequency] [-r <aggregated|atomic>] [-f failures_printed] [-a <ap_ssid>] [-k <ap_key>]" 1>&2
    exit 1
}

while getopts ':o:m:c:t:u:i:j:p:s:r:f:a:k:' opt; do
    case "${opt}" in
        o) TIMEOUT="${OPTARG}" ;;
        m) DEVICE_WORKER_MAPPING_FILE="${OPTARG}" ;;
        c) TEST_URL="${OPTARG}" ;;
        t) TEST_PARAMS="${OPTARG}" ;;
        u) TEST_RETRY_PARAMS="${OPTARG}" ;;
        i) MAX_RETRIES="${OPTARG}" ;;
        j) RETRIES_IF_UNCHANGED="${OPTARG}" ;;
        p) TEST_PATH="${OPTARG}" ;;
        s) STATE_CHECK_FREQUENCY="${OPTARG}" ;;
        r) RESULT_FORMAT="${OPTARG}" ;;
        f) FAILURES_PRINTED="${OPTARG}" ;;
        a) AP_SSID="${OPTARG}" ;;
        k) AP_KEY="${OPTARG}" ;;
        *) usage ;;
    esac
done

if [ -e "/home/testuser" ]; then
    export HOME=/home/testuser
fi

ANDROID_SERIALS=""
if [ -n "${DEVICE_WORKER_MAPPING_FILE}" ]; then
    deviceWorkerMapping="$(cat "${DEVICE_WORKER_MAPPING_FILE}" | grep -v '^$')"
    for deviceToWorker in ${deviceWorkerMapping}; do
        ANDROID_SERIALS="${ANDROID_SERIALS}$(echo "${deviceToWorker}" | cut -d';' -f1),"
    done
fi
ANDROID_SERIALS="${ANDROID_SERIALS%,}"


IFS=$','; for ANDROID_SERIAL in ${ANDROID_SERIALS}; do
    export ANDROID_SERIAL; wait_boot_completed "${TIMEOUT}"
done; unset IFS

IFS=$','; for ANDROID_SERIAL in ${ANDROID_SERIALS}; do
    export ANDROID_SERIAL; disable_suspend
done; unset IFS

# wait_homescreen() searches logcat output for
# 'Displayed com.android.launcher', but the log might be washed away when
# a lot of logs generated after it. When the function not executed in
# time, error occurs. This has been observer several times on lkft
# testing. Refer to the following link:
    # https://lkft.validation.linaro.org/scheduler/job/18918#L4721
# We are already using wait_boot_completed() to check boot status, lets
# comment out wait_homescreen() and see if wait_boot_completed() is
# sufficient.
# wait_homescreen "${TIMEOUT}"

# Increase the heap size. KVM devices in LAVA default to ~250M of heap
export _JAVA_OPTIONS="-Xmx350M"
java -version

# Download CTS/VTS test package or copy it from local disk.
if echo "${TEST_URL}" | grep "^http" ; then
    wget -S --progress=dot:giga "${TEST_URL}"
else
    cp "${TEST_URL}" ./
fi
file_name=$(basename "${TEST_URL}")
unzip -q "${file_name}"
rm -f "${file_name}"

if [ -d "${TEST_PATH}/results" ]; then
    mv "${TEST_PATH}/results" "${TEST_PATH}/results_$(date +%Y%m%d%H%M%S)"
fi

# FIXME removing timer-suspend from vts test as it breaks the testing in lava
if [ -e "${TEST_PATH}/testcases/vts/testcases/kernel/linux_kselftest/kselftest_config.py" ]; then
    sed -i "/suspend/d" "${TEST_PATH}"/testcases/vts/testcases/kernel/linux_kselftest/kselftest_config.py
fi

# try to connect wifi if AP information specified
IFS=$','; for ANDROID_SERIAL in ${ANDROID_SERIALS}; do
    export ANDROID_SERIAL; adb_join_wifi "${AP_SSID}" "${AP_KEY}"
done; unset IFS

# Run tradefed test.
info_msg "About to run tradefed shell on following devices: ${ANDROID_SERIALS}"

# This part is critical: if this is set, TradeFed will only connect to the one specified device.
unset ANDROID_SERIAL

returnValue=0
./tradefed-runner-multinode.py -t "${TEST_PARAMS}" -u "${TEST_RETRY_PARAMS}" -i "${MAX_RETRIES}" \
    -j "${RETRIES_IF_UNCHANGED}" -p "${TEST_PATH}" -s "${STATE_CHECK_FREQUENCY}" \
    -r "${RESULT_FORMAT}" -f "${FAILURES_PRINTED}" -m "${DEVICE_WORKER_MAPPING_FILE}" \
    || returnValue=$?

if [ "${returnValue}" -ne 0 ]; then
    warn_msg "The TradeFed runner reported failure."
fi

IFS=$','; for ANDROID_SERIAL in ${ANDROID_SERIALS}; do
    export ANDROID_SERIAL; disable_suspend false || true
done; unset IFS
