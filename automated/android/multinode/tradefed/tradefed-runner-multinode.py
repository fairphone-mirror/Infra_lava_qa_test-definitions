#!/usr/bin/env python3

import datetime
import os
import re
import sys
import shlex
import shutil
import subprocess
import xml.etree.ElementTree as ET
import pexpect
import argparse
import logging
import time

sys.path.insert(0, '../../../lib/')
import py_test_lib  # nopep8

OUTPUT = '%s/output' % os.getcwd()
RESULT_FILE = '%s/result.txt' % OUTPUT
TRADEFED_STDOUT = '%s/tradefed-stdout.txt' % OUTPUT
TRADEFED_LOGCAT = '%s/tradefed-logcat-%s.txt' % (OUTPUT, '%s')
AGGREGATED = 'aggregated'
ATOMIC = 'atomic'

class Device:
    tcpip_device_re = re.compile("^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d{1,5}$")
    EXEC_IN_LAVA = shutil.which('lava-send') is not None

    def __init__(self, serial_or_address, worker_job_id=None):
        self.serial_or_address = serial_or_address
        self.is_tcpip_device = bool(Device.tcpip_device_re.match(self.serial_or_address))
        self.tradefed_logcat_out = open(TRADEFED_LOGCAT % serial_or_address, 'w')
        self.tradefed_logcat = subprocess.Popen(['adb', '-s', serial_or_address, 'logcat'], stdout=self.tradefed_logcat_out)
        self.worker_job_id = worker_job_id
        self.worker_handshake_iteration = 1

    def ensure_available(self, logger, timeout=30):
        """
        High level function that encapsulates all logic for ensuring that a device is accessible.
        Returns a boolean indicating if this function succeeded. This function will only return once
        the device is available or no other options for reestablishing a connection are known.

        Keyword arguments:
        tradefed_pexpect -- pexpect spawnu object that allows to communicate with TradeFed
        logger -- logging.getLogger() object to paste some debug information
        """
        if self.check_available(timeout=timeout):
            logger.info('adb device %s is alive' % self.serial_or_address)
            # Tell the hosting worker that everything is fine
            self.worker_handshake('continue')
            return True

        logger.debug('adb connection to %s lost! Trying to reconnect...' % self.serial_or_address)

        # Tell the hosting worker that something is broken
        # This call will only return once the device is up and running again, if possible.
        self.worker_handshake('reconnect')

        if self.try_reconnect():
            logger.debug('Successfully reconnected to %s!' % self.serial_or_address)
            return True

        logger.warning('adb connection to %s lost and reconnect failed!' % self.serial_or_address)

        # TODO should check if TradeFed detected the device.

        return False

    def check_available(self, timeout=30):
        return subprocess.run([
            'timeout', str(timeout),
            'adb', '-s', self.serial_or_address, 'shell',
            'echo', '%s:' % self.serial_or_address, 'OK']).returncode == 0

    def try_reconnect(self, reconnectTimeout=60):
        # NOTE: When running inside LAVA, self.is_tcpip_device == (self.worker_job_id is not None).
        # However, when running this script directly, there is no such thing as a remote worker ID,
        # and reconnect attempts to remote devices may still be useful.
        if not self.is_tcpip_device:
            # On local devices, we can currently only try to recover from fastboot.
            # This would be a good point for a hard reset.
            # NOTE: If the boot/reboot process takes longer than the specified timeout, this
            # function will return failure, but the device can still become accessible in the next
            # iteration of device availability checks.
            fastbootRebootTimeout = 10  # There is no point in waiting longer for fastboot
            subprocess.run(['timeout', str(fastbootRebootTimeout),
                'fastboot', '-s', self.serial_or_address, 'reboot'])
            bootTimeout = max(10, int(reconnectTimeout) - fastbootRebootTimeout)
            return subprocess.run(['sh', '-c', '. ../../../lib/sh-test-lib && '
                '. ../../../lib/android-test-lib && export ANDROID_SERIAL="%s" && '
                'wait_boot_completed %s' % (self.serial_or_address, bootTimeout)]).returncode == 0

        # adb may not yet have realized that the connection is broken
        subprocess.run(['adb', 'disconnect', self.serial_or_address])
        time.sleep(5) # adb connect ~often~ fails when called ~directly~ after disconnect.

        if subprocess.run(['timeout', str(reconnectTimeout), 'adb', 'connect',
            self.serial_or_address]).returncode != 0:
            return False
        if not self.check_available():
            return False
        # reestablish logcat connection
        self.tradefed_logcat.kill()
        self.tradefed_logcat = subprocess.Popen(['adb', '-s', self.serial_or_address, 'logcat'],
            stdout=self.tradefed_logcat_out)
        return True

    def release(self):
        self.tradefed_logcat.kill()
        self.tradefed_logcat_out.close()
        self.worker_handshake('release')

    def worker_handshake(self, command):
        """
        This function implements the counterpart of wait-and-keep-local-device-accessible.yaml
        It is basically a no-op when running outside LAVA.
        """
        if (self.worker_job_id is None      # Nothing to do for local devices,
            or not Device.EXEC_IN_LAVA):    # and nothing to do when not called by LAVA.
            self.worker_handshake_iteration += 1
            return True

        # All commands except release are followed by a lava-send from the worker side.
        wait_for_acc = (command != 'release')

        subprocess.run(['lava-send',
                'master-sync-%s-%s' % (self.worker_job_id, str(self.worker_handshake_iteration)),
                'command=%s' % command])
        if wait_for_acc:
            subprocess.run(['lava-wait',
                    "worker-sync-%s-%s" % (self.worker_job_id, str(self.worker_handshake_iteration))])
            # TODO could check result variable from MultiNode cache
        self.worker_handshake_iteration += 1
        return True

def result_parser(xml_file, result_format):
    etree_file = open(xml_file)
    etree_content = etree_file.read()
    rx = re.compile("&#([0-9]+);|&#x([0-9a-fA-F]+);")
    endpos = len(etree_content)
    pos = 0
    while pos < endpos:
        # remove characters that don't conform to XML spec
        m = rx.search(etree_content, pos)
        if not m:
            break
        mstart, mend = m.span()
        target = m.group(1)
        if target:
            num = int(target)
        else:
            num = int(m.group(2), 16)
        # #x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD] | [#x10000-#x10FFFF]
        if not(num in (0x9, 0xA, 0xD) or
                0x20 <= num <= 0xD7FF or
                0xE000 <= num <= 0xFFFD or
                0x10000 <= num <= 0x10FFFF):
            etree_content = etree_content[:mstart] + etree_content[mend:]
            endpos = len(etree_content)
        pos = mend

    try:
        root = ET.fromstring(etree_content)
    except ET.ParseError as e:
        logger.error('xml.etree.ElementTree.ParseError: %s' % e)
        logger.info('Please Check %s manually' % xml_file)
        cleanup_and_exit(1)
    logger.info('Test modules in %s: %s'
                % (xml_file, str(len(root.findall('Module')))))
    failure_count = 0
    for elem in root.findall('Module'):
        # Naming: Module Name + Test Case Name + Test Name
        if 'abi' in elem.attrib.keys():
            module_name = '.'.join([elem.attrib['abi'], elem.attrib['name']])
        else:
            module_name = elem.attrib['name']

        if result_format == AGGREGATED:
            tests_executed = len(elem.findall('.//Test'))
            tests_passed = len(elem.findall('.//Test[@result="pass"]'))
            tests_failed = len(elem.findall('.//Test[@result="fail"]'))

            result = '%s_executed pass %s' % (module_name, str(tests_executed))
            py_test_lib.add_result(RESULT_FILE, result)

            result = '%s_passed pass %s' % (module_name, str(tests_passed))
            py_test_lib.add_result(RESULT_FILE, result)

            failed_result = 'pass'
            if tests_failed > 0:
                failed_result = 'fail'
            result = '%s_failed %s %s' % (module_name, failed_result,
                                          str(tests_failed))
            py_test_lib.add_result(RESULT_FILE, result)

            # output result to show if the module is done or not
            tests_done = elem.get('done', 'false')
            if tests_done == 'false':
                result = '%s_done fail' % module_name
            else:
                result = '%s_done pass' % module_name
            py_test_lib.add_result(RESULT_FILE, result)

            if args.FAILURES_PRINTED > 0 and failure_count < args.FAILURES_PRINTED:
                # print failed test cases for debug
                test_cases = elem.findall('.//TestCase')
                for test_case in test_cases:
                    failed_tests = test_case.findall('.//Test[@result="fail"]')
                    for failed_test in failed_tests:
                        test_name = '%s/%s.%s' % (module_name,
                                                  test_case.get("name"),
                                                  failed_test.get("name"))
                        failures = failed_test.findall('.//Failure')
                        failure_msg = ''
                        for failure in failures:
                            failure_msg = '%s \n %s' % (failure_msg,
                                                        failure.get('message'))

                        logger.info('%s %s' % (test_name, failure_msg.strip()))
                        failure_count += 1
                        if failure_count > args.FAILURES_PRINTED:
                            logger.info('There are more than %d test cases '
                                        'failed, the output for the rest '
                                        'failed test cases will be '
                                        'skipped.' % (args.FAILURES_PRINTED))
                            #break the for loop of failed_tests
                            break
                    if failure_count > args.FAILURES_PRINTED:
                        #break the for loop of test_cases
                        break

        if result_format == ATOMIC:
            test_cases = elem.findall('.//TestCase')
            for test_case in test_cases:
                tests = test_case.findall('.//Test')
                for atomic_test in tests:
                    atomic_test_result = atomic_test.get("result")
                    atomic_test_name = "%s/%s.%s" % (module_name,
                                                     test_case.get("name"),
                                                     atomic_test.get("name"))
                    py_test_lib.add_result(
                        RESULT_FILE, "%s %s" % (atomic_test_name,
                                                atomic_test_result))

class RetryCheck:
    def __init__(self, total_max_retries, retries_if_unchanged):
        self.total_max_retries = total_max_retries
        self.retries_if_unchanged = retries_if_unchanged
        self.current_retry = 0
        self.current_unchanged = 0
        self.last_value = None

    def post_result(self, value):
        self.current_retry += 1
        if value == self.last_value:
            self.current_unchanged += 1
        else:
            self.current_unchanged = 1
            self.last_value = value

    def should_continue(self):
        return (self.current_retry < self.total_max_retries
            and self.current_unchanged < self.retries_if_unchanged)

class ResultSummary:
    def __init__(self, failure_count, modules_completed, modules_total, timestamp):
        self.failure_count = int(failure_count)
        self.modules_completed = int(modules_completed)
        self.modules_total = int(modules_total)
        self.timestamp = timestamp

    def was_successful(self):
        return (self.failure_count == 0
            and self.modules_completed == self.modules_total)

    def __eq__(self, other):
        if isinstance(self, other.__class__):
            return self.__dict__ == other.__dict__
        return NotImplemented


parser = argparse.ArgumentParser()
parser.add_argument('-t', dest='TEST_PARAMS', required=True,
                    help="tradefed shell test parameters")
parser.add_argument('-u', dest='TEST_RETRY_PARAMS', required=False,
                    help="tradefed shell test parameters for tradefed session retry")
parser.add_argument('-i', dest='MAX_RETRIES', required=False, default=10, type=int,
                    help="Maximum number of tradefed retry runs")
parser.add_argument('-j', dest='RETRIES_IF_UNCHANGED', required=False, default=3, type=int,
                    help="Number of retries if the failure count does not change.")
parser.add_argument('-p', dest='TEST_PATH', required=True,
                    help="path to tradefed package top directory")
parser.add_argument('-s', dest='STATE_CHECK_FREQUENCY', required=False, default=60, type=int,
                    help="Every STATE_CHECK_FREQUENCY seconds, the state of connected devices is \
                    checked and the last few lines TradeFed output are printed. Increase this time \
                    for large test suite runs to reduce the noise in the LAVA logs.")
parser.add_argument('-r', dest='RESULTS_FORMAT', required=False,
                    default=AGGREGATED, choices=[AGGREGATED, ATOMIC],
                    help="The format of the saved results. 'aggregated' means number of \
                    passed and failed tests are recorded for each module. 'atomic' means \
                    each test result is recorded separately")
parser.add_argument('-m', dest='DEVICE_WORKER_MAPPING_FILE', required=True,
                    help="List of adb devices to be used for testing. For devices connected via \
                    adb tcpip, the LAVA worker job id should be given as second column, separated \
                    by semicolon.")

## The total number of failed test cases to be printed for this job
## Print too much failures would cause the lava job timed out
## Default to not print any failures
parser.add_argument('-f', dest='FAILURES_PRINTED', type=int,
                    required=False, default=0,
                    help="Speciy the number of failed test cases to be\
                    printed, 0 means not print any failures.")

args = parser.parse_args()

if os.path.exists(OUTPUT):
    suffix = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    shutil.move(OUTPUT, '%s_%s' % (OUTPUT, suffix))
os.makedirs(OUTPUT)

# Setup logger.
# There might be an issue in lava/local dispatcher, most likely problem of
# pexpect. It prints the messages from print() last, not by sequence.
# Use logging and subprocess.run() to work around this.
logger = logging.getLogger('Tradefed')
logger.setLevel(logging.DEBUG)
ch = logging.StreamHandler()
ch.setLevel(logging.DEBUG)
formatter = logging.Formatter('%(asctime)s - %(name)s: %(levelname)s: %(message)s')
ch.setFormatter(formatter)
logger.addHandler(ch)

devices = []
try:
    with open(args.DEVICE_WORKER_MAPPING_FILE) as mappingFile:
        for line in filter(None, (line.rstrip() for line in mappingFile)):
            deviceToWorker = line.split(sep=";")
            device_address = deviceToWorker[0]
            worker_job_id = None if (len(deviceToWorker)==1 or not deviceToWorker[1]) else deviceToWorker[1]
            devices.append(Device(device_address, worker_job_id))
except OSError as e:
    logger.error("Mapping file cannot be opened: %s" % args.DEVICE_WORKER_MAPPING_FILE)
    sys.exit(1)

logger.info('Configured devices:')
for device in devices:
    if device.worker_job_id is None:
        logger.info("%s (locally connected via USB)" % device.serial_or_address)
    else:
        logger.info("%s (remote worker job id: %s)" % (device.serial_or_address, device.worker_job_id))

def release_all_devices():
    for device in devices:
        device.release()

def cleanup_and_exit(exit_code = 0):
    release_all_devices()
    sys.exit(exit_code)


tradefed_stdout = open(TRADEFED_STDOUT, 'w')

logger.info('Test params: %s' % args.TEST_PARAMS)
logger.info('Starting TradeFed shell and waiting for device detection...')

command = None
prompt = None
results_heading_re = None
results_line_re = None
if args.TEST_PATH == "android-cts":
    command = "android-cts/tools/cts-tradefed"
    prompt = "cts-tf >"
    results_heading_re = re.compile(r'Session\s+Pass\s+Fail\s+Modules\s+Complete\s+Result Directory\s+Test Plan\s+Device serial\(s\)\s+Build ID\s+Product')
    results_line_re_without_session = r'\s+(\d+\s+){3,3}(of)\s+\d+\s+'

if command is None:
    logger.error("Not supported path: %s" % args.TEST_PATH)
    cleanup_and_exit(1)

device_detected_re = re.compile(r'DeviceManager: Detected new device ')
device_detected_search_re = re.compile(r'DeviceManager: Detected new device .*$', flags = re.M)
tradefed_start_retry_count = 5
all_devices_names = set(device.serial_or_address for device in devices)
for tradefed_start_retry in range(tradefed_start_retry_count):
    child = pexpect.spawnu(command, logfile=tradefed_stdout)
    try:
        devices_to_detect = all_devices_names.copy()
        while devices_to_detect:
            # Find and parse output lines following this pattern:
            # 04-23 12:30:33 I/DeviceManager: Detected new device serial_or_address
            child.expect(device_detected_re, timeout=30)
            output_lines = subprocess.check_output(['tail', TRADEFED_STDOUT]).decode("utf-8")
            matches = [ match[1].strip() for match in
                (device_detected_re.split(line_match)
                    for line_match in device_detected_search_re.findall(output_lines))
                if len(match) == 2 and match[1] ]
            for match in matches:
                try:
                    devices_to_detect.remove(match)
                except KeyError:
                    if not match in all_devices_names:
                        logger.debug('Unexpected device detected: %s' % match)

    except (pexpect.TIMEOUT, pexpect.EOF):
        logger.warning('TradeFed did not detect all devices. Checking device availability and restarting TradeFed...')
        child.terminate(force=True)
        missing_devices = [ device for device in devices if device.serial_or_address in devices_to_detect ]
        for device in missing_devices:
            if not device.ensure_available(logger=logger):
                logger.error('adb device %s is not available and reconnection attempts failed. '
                    'Aborting.' % device.serial_or_address)
                cleanup_and_exit(1)

if devices_to_detect:
    logger.error('TradeFed did not detect all available devices after %s retries. Aborting.'
        % tradefed_start_retry_count)
    cleanup_and_exit(1)

logger.info('Starting TradeFed shell test.')
try:
    child.expect(prompt, timeout=60)
    child.sendline(args.TEST_PARAMS)
except pexpect.TIMEOUT:
    result = 'lunch-tf-shell fail'
    py_test_lib.add_result(RESULT_FILE, result)

retry_check = RetryCheck(args.MAX_RETRIES, args.RETRIES_IF_UNCHANGED)

# Loop while TradeFed is running.
# This loop will rerun TradeFed if requested, until the number of failures stabilizes or a maximum
# number of retries is reached.
# Meanwhile, try to keep all devices accessible. For remote devices, use handshakes to inform remote
# workers that their locally connected device needs to be reset.
# The worker host side of the LAVA MultiNode messages is implemented in
# wait-and-keep-local-device-accessible.yaml
fail_to_complete = False
# Assuming TradeFed is started from a clean environment, the first run will have the id 0
# Each retry gets a new session id.
tradefed_session_id = 0
result_summary = None
while child.isalive():
    subprocess.run('echo')
    subprocess.run(['echo', '--- line break ---'])
    logger.info('Checking adb connectivity...')
    living_devices = []
    for device in devices:
        if device.ensure_available(logger=logger, timeout=30):
            living_devices.append(device)
            continue
        logger.debug('Dumping state of adb/usb devices.')
        child.sendline('dump logs')
        subprocess.run(['sh', '-c', '. ../../../lib/sh-test-lib && . ../../../lib/android-test-lib '
            '&& adb_debug_info'])
        logger.debug('"adb devices" output')
        subprocess.run(['adb', 'devices'])

    if not living_devices:
        logger.error('adb connection to all devices lost!! Will wait for 5 minutes and terminating '
            'tradefed shell test as adb connection is lost!')
        time.sleep(300)
        child.terminate(force=True)
        result = 'check-adb-connectivity fail'
        py_test_lib.add_result(RESULT_FILE, result)
        break

    logger.info("Currently available devices: %s" %
        [device.serial_or_address for device in living_devices ])

    # Check if all tests finished every minute.
    m = child.expect(['ResultReporter: Full Result:',
                      'ConsoleReporter:.*Test run failed to complete.',
                      pexpect.TIMEOUT],
                     timeout=args.STATE_CHECK_FREQUENCY)

    # TradeFed run not finished yet, continue to wait.
    if m == 2:
        # Flush pexpect input buffer.
        child.expect(['.+', pexpect.TIMEOUT, pexpect.EOF], timeout=1)
        logger.info('Printing tradefed recent output...')
        subprocess.run(['tail', TRADEFED_STDOUT])
        continue

    # A module or test run failed to complete. This is a case for TradeFed retry
    if m == 1:
        fail_to_complete = True
        logger.warning('TradeFed reported failure to complete a module.')
        # TradeFed didn't report completion yet, so keep going.
        continue

    assert m == 0

    # All tests finished. Check if rerunning is necessary/sensible.
    # Once all tests and reruns finished, exit from TradeFed shell to throw EOF,
    # which sets child.isalive() to false.
    try:
        logger.debug('Checking TradeFed session result...')
        child.expect(prompt, timeout=60)
        child.sendline('list results')
        child.expect(results_heading_re, timeout=60)
        results_line_re = re.compile('(%s)%s' %
            (str(tradefed_session_id), # Expect the current session ID in the output
            results_line_re_without_session))
        child.expect(results_line_re, timeout=60)
        output_lines = subprocess.check_output(['tail', TRADEFED_STDOUT])
        output_lines_match = results_line_re.search(str(output_lines))
        if output_lines_match is None:
            logger.error('Unexpected TradeFed output. Could not find expected results line for the \
                current TradeFed session (%s)' % str(tradefed_session_id))
            cleanup_and_exit(1)
        # Expected column contents: see results_heading_re
        result_line_columns = re.split(r'\s+', output_lines_match.group())
        pass_count = result_line_columns[1]
        failure_count = result_line_columns[2]
        modules_completed = result_line_columns[3]
        modules_total = result_line_columns[5]
        timestamp = result_line_columns[6]
        result_summary = ResultSummary(failure_count, modules_completed, modules_total, timestamp)
        retry_check.post_result(result_summary)
        logger.info('Finished TradeFed session %s. %s of %s modules completed with %s passed ' \
            'tests and %s failures.' % (tradefed_session_id, str(modules_completed),
                str(modules_total), str(pass_count), str(failure_count)))
    except (pexpect.TIMEOUT, pexpect.EOF) as e:
        logger.error('Unexpected TradeFed output/behavior while trying to fetch test run results. '
            'Printing the exception and killing the TradeFed process...')
        print(e)
        child.terminate(force=True)
        break

    # Retry if necessary and applicable.
    # NOTE: both checks here should be equivalent, but checking both of them might make the TradeFed
    # output parsing more reliable.
    if not result_summary.was_successful() or fail_to_complete:
        if args.TEST_RETRY_PARAMS is None:
            logger.debug('NOT retrying TradeFed session as TEST_RETRY_PARAMS is not defined.')
        elif not retry_check.should_continue():
            logger.info('NOT retrying TradeFed session as maximum number of retries is reached.')
        else:
            logger.info('Retrying with results of session %s' % tradefed_session_id)
            try:
                child.expect(prompt, timeout=60)
                child.sendline('%s --retry %s' % (args.TEST_RETRY_PARAMS, str(tradefed_session_id)))
                tradefed_session_id += 1
                fail_to_complete = False # Reset as we have a new chance to complete.
            except pexpect.TIMEOUT:
                print(e)
                logger.error('Timeout while starting a TradeFed retry. Force killing the child process...')
                child.terminate(force=True)
                break
            continue

    try:
        child.expect(prompt, timeout=60)
        logger.debug('Sending "exit" command to TF shell...')
        child.sendline('exit')
        child.expect(pexpect.EOF, timeout=60)
        logger.debug('Child process ended properly.')
    except pexpect.TIMEOUT as e:
        print(e)
        logger.debug('Timeout while trying to exit cleanly, force killing child process...')
        child.terminate(force=True)
        break

if fail_to_complete:
    py_test_lib.add_result(RESULT_FILE, 'tradefed-test-run fail')
else:
    py_test_lib.add_result(RESULT_FILE, 'tradefed-test-run pass')

logger.info('Tradefed test finished')
for device in devices:
    device.release()

tradefed_stdout.close()

# Locate and parse test result.
# Print only a summary of the last retry, if applicable.
result_subdir = '' if result_summary is None else result_summary.timestamp
result_dir = os.path.join(args.TEST_PATH, 'results', result_subdir)
test_result = 'test_result.xml'
if os.path.exists(result_dir) and os.path.isdir(result_dir):
    for root, dirs, files in os.walk(result_dir):
        for name in files:
            if name == test_result:
                result_parser(os.path.join(root, name), args.RESULTS_FORMAT)
