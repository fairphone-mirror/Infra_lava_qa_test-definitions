#!/usr/bin/env python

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

sys.path.insert(0, '../../lib/')
import py_test_lib  # nopep8


OUTPUT = '%s/output' % os.getcwd()
RESULT_FILE = '%s/result.txt' % OUTPUT
TRADEFED_STDOUT = '%s/tradefed-stdout.txt' % OUTPUT
TRADEFED_LOGCAT = '%s/tradefed-logcat-%s.txt' % (OUTPUT, '%s')
TEST_PARAMS = ''
AGGREGATED = 'aggregated'
ATOMIC = 'atomic'

class Device:
    ip_port_rx = re.compile("^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d{1,5}$")
    def __init__(self, serial_or_address, worker_job_id=None):
        self.serial_or_address = serial_or_address
        self.connection_is_tcpip = bool(Device.ip_port_rx.match(serial_or_address))
        self.tradefed_logcat_out = open(TRADEFED_LOGCAT % serial_or_address, 'w')
        self.tradefed_logcat = subprocess.Popen(['adb', '-s', serial_or_address, 'logcat'], stdout=self.tradefed_logcat_out)
        self.worker_job_id = worker_job_id

    def check_available(self, timeout=30):
        return subprocess.call(['timeout', str(timeout), 'adb', '-s', self.serial_or_address, 'shell', 'echo', 'OK']) == 0

    def try_reconnect(self, reconnectTimeout=60):
        if not self.connection_is_tcpip:
            return False
        # adb may not yet have realized that the connection is broken
        subprocess.call(['adb', 'disconnect', self.serial_or_address])

        if subprocess.call(['timeout', str(reconnectTimeout), 'adb', 'connect',
            self.serial_or_address]) != 0:
            return False
        if not self.check_available():
            return False
        # reestablish logcat connection
        self.tradefed_logcat.kill()
        self.tradefed_logcat = subprocess.Popen(['adb', '-s', self.serial_or_address, 'logcat'], stdout=self.tradefed_logcat_out)
        return True

    def disconnect(self):
        self.tradefed_logcat.kill()
        self.tradefed_logcat_out.close()

def result_parser(xml_file, result_format):
    etree_file = open(xml_file, 'rb')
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
        sys.exit(1)
    logger.info('Test modules in %s: %s'
                % (xml_file, str(len(root.findall('Module')))))
    failures_count = 0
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

            if args.FAILURES_PRINTED > 0 and failures_count < args.FAILURES_PRINTED:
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
                        failures_count = failures_count + 1
                        if failures_count > args.FAILURES_PRINTED:
                            logger.info('There are more than %d test cases '
                                        'failed, the output for the rest '
                                        'failed test cases will be '
                                        'skipped.' % (args.FAILURES_PRINTED))
                            #break the for loop of failed_tests
                            break
                    if failures_count > args.FAILURES_PRINTED:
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


parser = argparse.ArgumentParser()
parser.add_argument('-t', dest='TEST_PARAMS', required=True,
                    help="tradefed shell test parameters")
parser.add_argument('-p', dest='TEST_PATH', required=True,
                    help="path to tradefed package top directory")
parser.add_argument('-r', dest='RESULTS_FORMAT', required=False,
                    default=AGGREGATED, choices=[AGGREGATED, ATOMIC],
                    help="The format of the saved results. 'aggregated' means number of \
                    passed and failed tests are recorded for each module. 'atomic' means \
                    each test result is recorded separately")
parser.add_argument('-s', dest='ANDROID_SERIALS_CSV', required=False,
                    help="Comma-separated list of serial numbers or IP addresses of devices to be used in the test. \
                    If this is not specified, exactly one device must visible to adb.")
parser.add_argument('-m', dest='DEVICE_WORKER_MAPPING_FILE', required=False,
                    help="TODO document")

## The total number of failed test cases to be printed for this job
## Print too much failures would cause the lava job timed out
## Default to not print any failures
parser.add_argument('-f', dest='FAILURES_PRINTED', type=int,
                    required=False, default=0,
                    help="Speciy the number of failed test cases to be\
                    printed, 0 means not print any failures.")

args = parser.parse_args()
# TEST_PARAMS = args.TEST_PARAMS

if os.path.exists(OUTPUT):
    suffix = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    shutil.move(OUTPUT, '%s_%s' % (OUTPUT, suffix))
os.makedirs(OUTPUT)

# Setup logger.
# There might be an issue in lava/local dispatcher, most likely problem of
# pexpect. It prints the messages from print() last, not by sequence.
# Use logging and subprocess.call() to work around this.
logger = logging.getLogger('Tradefed')
logger.setLevel(logging.DEBUG)
ch = logging.StreamHandler()
ch.setLevel(logging.DEBUG)
formatter = logging.Formatter('%(asctime)s - %(name)s: %(levelname)s: %(message)s')
ch.setFormatter(formatter)
logger.addHandler(ch)

# List locally connected devices (that do not have a worker job id)
ANDROID_SERIALS = args.ANDROID_SERIALS_CSV.split(',') \
    if args.ANDROID_SERIALS_CSV is not None else None
if ANDROID_SERIALS is None:
    try:
        output = subprocess.check_output(['adb', 'get-serialno'], stderr=subprocess.STDOUT).strip()
        ANDROID_SERIALS = [output]
    except subprocess.CalledProcessError as e:
        logger.error("Exactly one device must be present if not providing serial numbers (error: %s)" \
            % e.output)
        sys.exit(1)

tradefed_stdout = open(TRADEFED_STDOUT, 'w')

# NOTE: Don't depend on the serial or IP of the device as identifier, as this may potentially change
# at runtime (even though this case is not yet considered).
devices = [ Device(serial_or_address) for serial_or_address in ANDROID_SERIALS ]

# Now append remote devices:
if args.DEVICE_WORKER_MAPPING_FILE is None:
    logger.info("No device mapping file defined, assuming to work only on locally connected devices.")
else:
    try:
        with open(args.DEVICE_WORKER_MAPPING_FILE) as mappingFile:
            for line in mappingFile:
                workerToDevice = line.strip().split(sep=";")
                worker_job_id=workerToDevice[0]
                deviceAddress=workerToDevice[1]
                previousDevice = [d for d in devices if d.serial_or_address == deviceAddress]
                if len(previousDevice) != 0:
                    previousDevice[0].worker_job_id = worker_job_id
                else:
                    devices.append(Device(deviceAddress, worker_job_id))
    except OSError as e:
        logger.error("Mapping file cannot be opened: %s" % args.DEVICE_WORKER_MAPPING_FILE)
        sys.exit(1)

logger.info('Configured devices:')
for device in devices:
    if device.worker_job_id is None:
        logger.info("%s (locally connected via USB)" % device.serial_or_address)
    else:
        logger.info("%s (remote worker job id: %s" % (device.serial_or_address, device.worker_job_id))

tradefed_stdout = open(TRADEFED_STDOUT, 'w')

logger.info('Test params: %s' % args.TEST_PARAMS)
logger.info('Starting tradefed shell test...')

command = None
prompt = None
if args.TEST_PATH == "android-cts":
    command = "android-cts/tools/cts-tradefed"
    prompt = "cts-tf >"
if args.TEST_PATH == "android-vts":
    os.environ["VTS_ROOT"] = os.getcwd()
    command = "android-vts/tools/vts-tradefed"
    prompt = "vts-tf >"

if command is None:
    logger.error("Not supported path: %s" % args.TEST_PATH)
    sys.exit(1)

vts_monitor_enabled = False
if command == 'android-vts/tools/vts-tradefed' and \
        os.path.exists('android-vts/testcases/vts/script/monitor-runner-output.py'):
    vts_monitor_enabled = True
    vts_run_details = open('{}/vts_run_details.txt'.format(OUTPUT), 'w')
    monitor_cmd = 'android-vts/testcases/vts/script/monitor-runner-output.py -m'
    monitor_vts_output = subprocess.Popen(shlex.split(monitor_cmd), stderr=subprocess.STDOUT, stdout=vts_run_details)

child = pexpect.spawn(command, logfile=tradefed_stdout)
try:
    child.expect(prompt, timeout=60)
    child.sendline(args.TEST_PARAMS)
except pexpect.TIMEOUT:
    result = 'lunch-tf-shell fail'
    py_test_lib.add_result(RESULT_FILE, result)

# Loop while TradeFed is running.
# Meanwhile, try to keep all devices accessible. For remote devices, use handshakes to inform remote
# workers that their locally connected device needs to be reset.
# The worker host side of the LAVA MultiNode messages is implemented in
# wait-and-keep-local-device-accessible.yaml
fail_to_complete = False
iteration = 0
while child.isalive():
    iteration += 1  # see worker side: both roles have to start with the same iteration count (1)
    subprocess.call('echo')
    subprocess.call(['echo', '--- line break ---'])
    logger.info('Checking adb connectivity...')
    have_living_devices = False
    for device in devices:
        if device.check_available(timeout=30):
            logger.info('adb device %s is alive' % device.serial_or_address)
            have_living_devices = True
            # Tell the hosting worker that everything is fine
            subprocess.call(['lava-send',
                "master-sync-%s-%s command=continue" % (device.worker_job_id, iteration)])
            subprocess.call(['lava-wait',
                "worker-sync-%s-%s" % (device.worker_job_id, iteration)])
            continue

        logger.debug('adb connection to %s lost! Trying to reconnect...' % device.serial_or_address)
        # Tell the hosting worker that something is broken
        subprocess.call(['lava-send',
            "master-sync-%s-%s command=reconnect" % (device.worker_job_id, iteration)])
        # Wait until this is done, it may take a while.
        # The hosting worker should make sure that the device is completely booted and available
        # via adb tcpip, if possible. (The worker has usb access and this more control over the device.)
        subprocess.call(['lava-wait',
            "worker-sync-%s-%s" % (device.worker_job_id, iteration)])
        # Now we could read the "result" value from the MultiNode cache, but well, if we can
        # reconnect we know that it works.

        if device.try_reconnect():
            logger.debug('Successfully reconnected to %s!' % device.serial_or_address)
        else:
            logger.warning('adb connection to %s lost and reconnect failed! Trying to continue with remaining devices' % device.serial_or_address)

        logger.debug('Dumping state of adb/usb devices.')
        child.sendline('d l')
        subprocess.call(['sh', '-c', '. ../../lib/sh-test-lib && . ../../lib/android-test-lib && adb_debug_info'])
        logger.debug('"adb devices" output')
        subprocess.call(['adb', 'devices'])

    if not have_living_devices:
        logger.error('adb connection to all devices lost!! Will wait for 5 minutes and terminating tradefed shell test as adb connection is lost!')
        time.sleep(300)
        child.terminate(force=True)
        result = 'check-adb-connectivity fail'
        py_test_lib.add_result(RESULT_FILE, result)
        break

    # Check if all tests finished every minute.
    m = child.expect(['ResultReporter: Full Result:',
                      'ConsoleReporter:.*Test run failed to complete.',
                      pexpect.TIMEOUT],
                     timeout=60)
    # Once all tests finshed, exit from tf shell to throw EOF, which sets child.isalive() to false.
    if m == 0:
        try:
            child.expect(prompt, timeout=60)
            logger.debug('Sending "exit" command to TF shell...')
            child.sendline('exit')
            child.expect(pexpect.EOF, timeout=60)
            logger.debug('Child process ended properly.')
        except pexpect.TIMEOUT as e:
            print(e)
            logger.debug('Unsuccessful clean exit, force killing child process...')
            child.terminate(force=True)
            break
    # Mark test run as fail when a module or the whole run failed to complete.
    elif m == 1:
        fail_to_complete = True
    # CTS not finished yet, continue to wait.
    elif m == 2:
        # Flush pexpect input buffer.
        child.expect(['.+', pexpect.TIMEOUT, pexpect.EOF], timeout=1)
        logger.info('Printing tradefed recent output...')
        subprocess.call(['tail', TRADEFED_STDOUT])

iteration += 1

if fail_to_complete:
    py_test_lib.add_result(RESULT_FILE, 'tradefed-test-run fail')
else:
    py_test_lib.add_result(RESULT_FILE, 'tradefed-test-run pass')

logger.info('Tradefed test finished')
for device in devices:
    subprocess.call(['lava-send', "master-sync-%s-%s command=release" % (device.worker_job_id, iteration)])
    device.disconnect()

tradefed_stdout.close()
if vts_monitor_enabled:
    monitor_vts_output.kill()
    vts_run_details.close()

# Locate and parse test result.
result_dir = '%s/results' % args.TEST_PATH
test_result = 'test_result.xml'
if os.path.exists(result_dir) and os.path.isdir(result_dir):
    for root, dirs, files in os.walk(result_dir):
        for name in files:
            if name == test_result:
                result_parser(os.path.join(root, name), args.RESULTS_FORMAT)
