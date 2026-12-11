# -*- coding: utf-8 -*-
"""
Created on Tue Jan  9 13:14:44 2024

@author: Jared.Strauch
"""
import sys

from selenium.common import NoAlertPresentException
#sys.stdout = open('logfile.txt', 'w')
class Logger:
    def __init__(self, filename):
            self.terminal = sys.stdout
            self.log = open(filename, 'a')
    def write(self, message):
            self.terminal.write(message)
            self.terminal.flush()
            self.log.write(message)
            self.log.flush()
    def flush(self):
        self.terminal.flush()
        self.log.flush()
sys.stdout = Logger("logfile.txt")

import os
from tqdm import tqdm
import time
import traceback
from selenium.webdriver.common.alert import Alert
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By              
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support.ui import Select
from selenium.common.exceptions import NoSuchElementException, ElementNotInteractableException
from selenium.common.exceptions import ElementNotInteractableException
from selenium.common.exceptions import StaleElementReferenceException
from selenium.common.exceptions import TimeoutException
import warnings
import numpy as np
import pandas as pd
from bs4 import BeautifulSoup
from datetime import datetime
from io import StringIO
import re
from dotenv import load_dotenv
from dateutil.relativedelta import relativedelta
from pandas._libs.tslibs.parsing import DateParseError
from epiweeks import Week
from custom_decorator import  error_handle 

load_dotenv()

def generator():
    while True:
        yield

reviewed_ids = []
what_do = []
action_offsets = []
merges = []
merge_ids = []
#newly added lists to send emails to epi's
Female_handled_epi_ids = []
Hep_inv_assign_ids = []
caseless_assign_ids = []
perinatal_inv_ids = []
no_collection_date_ids = []
below_36_months_ids = []
send_inv_email_ids = []
send_alt_email_ids = []

def activity_dataframe():
    actions = []
    for index, start in enumerate(action_offsets):
        end = action_offsets[index + 1] if index + 1 < len(action_offsets) else len(what_do)
        actions.append("; ".join(str(action) for action in what_do[start:end]))
    return pd.DataFrame({'Lab ID': reviewed_ids, 'Action': actions})

def extract_reference_range_upper_limit(test_result):
    match = re.search(r'(\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?)', str(test_result))
    if match is None:
        return None
    return re.split(r'\s*-\s*', match.group(1))[-1]

def extract_genotype_result(result_column):
    result_values = result_column.astype(str)
    tagged_genotype = result_values.str.extract(r'(\d+[A-Za-z])').loc[0, 0]
    if pd.isna(tagged_genotype):
        return result_values.str.extract(r'(\d+)').loc[0, 0]
    return tagged_genotype

is_in_production = os.getenv('ENVIRONMENT', 'production') != 'development'

@error_handle
def start_audrey(username, password, login_complete=None, is_logged_in=False):
    warnings.simplefilter(action='ignore', category=FutureWarning)
    pd.options.mode.chained_assignment = None

    from .audrey import Audrey

    from bot_env import is_production, target_site_label
    print(f"[audrey] target site: {target_site_label('audrey')}")
    NBS = Audrey(production=is_production('audrey'))

    NBS.set_credentials(username, password)
    NBS.log_in(is_logged_in)
    if login_complete is not None:
        login_complete.set()
    attempt_counter = 0
    NBS.get_db_connection_info()
    NBS.get_patient_table()
    NBS.pause_for_database()

    NBS.SendEmailToStartAudrey()
    
    def is_this_each_js_error(exc):
        return 'this.each is not a function' in str(exc)

    def safe_click(xpath, label, primary_attempts=4, fallback_attempts=3, primary_step=15, fallback_step=10):
        """Click with wait/retry and JS-click fallback. Returns True on success."""
        for i in range(primary_attempts):
            try:
                timeout = NBS.wait_before_timeout + i * primary_step
                WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, xpath))).click()
                return True
            except TimeoutException:
                print(f"TimeoutException for {label}, trying again... retry_number: {i}")
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException for {label}, trying again... retry_number: {i}")
                time.sleep(2)
            except NoSuchElementException:
                print(f"No {label} found, trying again... retry_number: {i}")
                time.sleep(1)
            except Exception as e:
                print(f"{e} has occured for {label}, retry_number: {i}")
                if is_this_each_js_error(e):
                    time.sleep(1)

        for i in range(fallback_attempts):
            try:
                timeout = NBS.wait_before_timeout + i * fallback_step
                WebDriverWait(NBS, timeout).until(EC.presence_of_element_located((By.XPATH, xpath)))
                WebDriverWait(NBS, timeout).until(EC.visibility_of_element_located((By.XPATH, xpath)))
                element = NBS.find_element(By.XPATH, xpath)
                try:
                    element.click()
                except Exception:
                    NBS.execute_script("arguments[0].click();", element)
                return True
            except Exception as e:
                print(f"Visibility Check: {e} has occured for {label}, retry_number: {i}")
                if is_this_each_js_error(e):
                    time.sleep(1)

        return False

    def select_closed_investigation_status(driver, investigation_status_down_arrow):
        """Select the Closed option based on text, not a hardcoded option index."""
        try:
            WebDriverWait(driver, driver.wait_before_timeout).until(
                EC.element_to_be_clickable((By.XPATH, investigation_status_down_arrow))
            ).click()
            for attempt in range(5):
                try:
                    status_select = WebDriverWait(driver, driver.wait_before_timeout).until(
                        EC.presence_of_element_located((By.ID, 'INV109'))
                    )
                    select = Select(status_select)
                    for option in select.options:
                        option_text = (option.text or '').strip().lower()
                        if option_text == 'closed':
                            option.click()
                            return True
                    time.sleep(1)
                except (NoSuchElementException, StaleElementReferenceException, TimeoutException):
                    time.sleep(1)
            print('Closed investigation option not found in INV109 dropdown.')
            return False
        except Exception as e:
            print(f'Unable to set investigation status to closed: {e}')
            return False

    # These accumulator lists are module-level; clear them so a fresh round-robin
    # pass starts clean and doesn't re-save / re-email the previous pass's cases.
    for _lst in (reviewed_ids, what_do, action_offsets, merges, merge_ids, Female_handled_epi_ids,
                 Hep_inv_assign_ids, caseless_assign_ids, perinatal_inv_ids,
                 no_collection_date_ids, below_36_months_ids, send_inv_email_ids,
                 send_alt_email_ids):
        _lst.clear()
    reviewed_id_lookup = set()
    save_every = int(os.getenv("SAVE_EVERY_CASES", "10"))
    # Whole queue per pass (override the high backstop with MAX_CASES_PER_PASS).
    limit = int(os.getenv("MAX_CASES_PER_PASS", "500"))
    loop = tqdm(generator())
    for _ in loop:
        #check if the bot has gone through the set limit of reviews
        if loop.n >= limit:
            break

        # Incremental save: snapshot every save_every iterations so a hard kill
        # loses at most that batch, not the whole pass.
        if loop.n and loop.n % save_every == 0 and reviewed_ids:
            NBS.safe_save_excel(
                activity_dataframe(),
                f"Hepatitis_bot_activity_{datetime.now().date().strftime('%m_%d_%Y')}.xlsx",
            )
        #Go to Document Requiring Review
        for i in range(3):
            try:
                timeout = NBS.wait_before_timeout + i*10
                partial_link = 'Documents Requiring Review'
                WebDriverWait(NBS,timeout).until(EC.element_to_be_clickable((By.PARTIAL_LINK_TEXT, partial_link)))
                time.sleep(1)
                NBS.find_element(By.PARTIAL_LINK_TEXT, partial_link).click()
                break
            except TimeoutException:
                print(f"TimeoutException for {partial_link}, trying again... retry_number: {i}")
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException for partial_link, trying again... retry_number: {i}")
            except Exception as e:
                print(f"Error occurred while clicking on {partial_link}: {e}")
                continue
        #Sort review queue so that only hepatitis cases are listed
        clear_filter_path = '//*[@id="removeFilters"]/table/tbody/tr/td[2]/a'
        description_path = '(//*[@id="queueIcon"])[5]|/html/body/div[2]/form/div/table[2]/tbody/tr/td/table/thead/tr/th[6]/img'
        clear_checkbox_path = '//*[@id="parent"]/thead/tr/th[6]/div/label[2]/input'
        click_ok_path = '/html/body/div[2]/form/div/table[2]/tbody/tr/td/table/thead/tr/th[6]/div/label[1]/input[1]'
        click_cancel_path = '/html/body/div[2]/form/div/table[2]/tbody/tr/td/table/thead/tr/th[6]/div/label[1]/input[2]'
        submit_date_path = '//*[@id="parent"]/thead/tr/th[3]/a'
        #clear all filters
        for i in range(3):
            try:
                timeout = NBS.wait_before_timeout + i*10
                WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, clear_filter_path)))
                time.sleep(5)
                NBS.find_element(By.XPATH, clear_filter_path).click()
                break
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException for clear_filter_path, trying again... retry_number: {i}")
            except TimeoutException:
                print(f"TimeoutException for clear_filter_path, trying again... retry_number: {i}")
                       
        document_type_path = '/html/body/div[2]/form/div/table[2]/tbody/tr/td/table/thead/tr/th[2]/img'
        clear_document_checkbox = '//*[@id="parent"]/thead/tr/th[2]/div/label[2]/input'
        click_ok_doc_type ='//*[@id="b1"]'
        click_cancel_doc_type = '//*[@id="b2"]'
        filter_setup_ok = safe_click(document_type_path, 'document_type_path')
        if not filter_setup_ok:
            print('document_type_path failed (including possible this.each JS error). Resetting to home and continuing...')
            NBS.go_to_home()
            time.sleep(2)
            continue
        #clear checkboxes
        for i in range(3):
            try:
                timeout = NBS.wait_before_timeout + i*10
                WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, clear_document_checkbox)))
                time.sleep(1)
                NBS.find_element(By.XPATH, clear_document_checkbox).click()
                break
            except (StaleElementReferenceException , NoSuchElementException):
                print(f"StaleElementReferenceException for clear_document_checkbox, trying again... retry_number: {i}")
                time.sleep(1)
            except TimeoutException:
                print(f"TimeoutException for clear_document_checkbox, trying again... retry_number: {i}")
            except Exception as e:
                print(f"{e} has occured for clear_document_checkbox, retry_number: {i}")
       
        document_type = 'L'
        for i in range(3):
            try:
                results = NBS.find_elements(By.XPATH,f"//label[contains(text(),'{document_type}')]")
                for result in results:
                    result.click()
                    break
            except StaleElementReferenceException:
                    print(f"StaleElementReferenceException for document_type {document_type}, trying again... ")
            except NoSuchElementException:
                print(f"NoSuchElementException for document_type {document_type}, trying again... ")
            except Exception as e:
                print(f"{e} has occured for document_type {document_type}")

        #click ok
        for i in range(3): 
            try:
                timeout= NBS.wait_before_timeout + i*15
                #WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, click_ok_doc_type)))
                #NBS.find_element(By.XPATH,click_ok_doc_type).click()
                WebDriverWait(NBS, timeout).until(EC.visibility_of_element_located((By.XPATH, click_ok_doc_type)))
                WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, click_ok_doc_type))).click()
                break
            except TimeoutException:
                print(f"Timeout waiting for click_ok_doc_type, retry_number: {i}")
                #WebDriverWait(NBS,timeout).until(EC.element_to_be_clickable((By.XPATH, click_cancel_doc_type)))
                #NBS.find_element(By.XPATH,click_cancel_doc_type).click()
                WebDriverWait(NBS, timeout).until(EC.visibility_of_element_located((By.XPATH, click_cancel_doc_type)))
                WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, click_cancel_doc_type))).click()
                NBS.go_to_home()
                time.sleep(3)
                #NBS.Sleep()
                #this wont work if we are not running the for loop to cycle through the queue,
                #comment out if not running the whole thing
                continue
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException for click_ok_doc_type, trying again... retry_number: {i}")
            except Exception as e:
                print(f"{e} has occured for document_type {document_type}")
            except NoSuchElementException:
                #click cancel and go back to home page to wait for more ELRs
                #WebDriverWait(NBS,timeout).until(EC.element_to_be_clickable((By.XPATH, click_cancel_doc_type)))
                #NBS.find_element(By.XPATH,click_cancel_doc_type).click()
                WebDriverWait(NBS, timeout).until(EC.visibility_of_element_located((By.XPATH, click_cancel_doc_type)))
                WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, click_cancel_doc_type))).click()
                NBS.go_to_home()
                time.sleep(3)
                #NBS.Sleep()
                #this wont work if we are not running the for loop to cycle through the queue,
                #comment out if not running the whole thing
                continue
            time.sleep(1)

######## description dropdown code##############
        '''element = WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, description_path)))
        time.sleep(1)
        #element.click()
        WebDriverWait(NBS, NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, description_path))).click()'''
        filter_setup_ok = safe_click(description_path, 'description_path')
        if not filter_setup_ok:
            print('description_path failed (including possible this.each JS error). Resetting to home and continuing...')
            NBS.go_to_home()
            time.sleep(2)
            continue
        #clear checkboxes
        for i in range(3):
            try:
                timeout = NBS.wait_before_timeout + i*10
                #WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, clear_checkbox_path)))
                WebDriverWait(NBS, timeout).until(EC.presence_of_element_located((By.XPATH, clear_checkbox_path)))
                WebDriverWait(NBS, timeout).until(EC.visibility_of_element_located((By.XPATH, clear_checkbox_path)))
                time.sleep(1)
                #NBS.find_element(By.XPATH,clear_checkbox_path).click()
                element = NBS.find_element(By.XPATH, clear_checkbox_path)
                try:
                    element.click()
                except Exception as exc:
                    NBS.execute_script("arguments[0].click();", element)
                break
            except (StaleElementReferenceException , NoSuchElementException):
                print(f"StaleElementReferenceException for clear_checkbox, trying again... retry_number: {i}")
                time.sleep(1)
            except TimeoutException:
                print(f"TimeoutException for clear_checkbox, trying again... retry_number: {i}")
            except Exception as e:
                print(f"{e} has occured for clear_checkbox, retry_number: {i}")
        
        #select all hepatitis tests
        tests =  ["HCV","Hep", "HEP", "HAV", "HBV","Alanine", "ALT"]  #"HCV","Hep", "HEP", "HAV", "HBV","Alanine", "ALT"
        clicked_labels = []
        for test in tests:
            results = NBS.find_elements(By.XPATH,f"//label[contains(text(),'{test}')]")
            for result in results:
                try:
                    label_text = result.text.strip()
                    if label_text in clicked_labels:
                        continue
                    result.click()
                    clicked_labels.append(label_text)
                except StaleElementReferenceException:
                    print(f"StaleElementReferenceException for test {test}, trying again... ")
                except NoSuchElementException:
                    print(f"NoSuchElementException for test {test}, trying again... ")
                except Exception as e:
                    print(f"{e} has occured for tests")
        
        for i in range(3): 
            try:
                timeout= NBS.wait_before_timeout + i*10
                #WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, click_ok_path)))
                WebDriverWait(NBS, timeout).until(EC.presence_of_element_located((By.XPATH, click_ok_path)))
                WebDriverWait(NBS, timeout).until(EC.visibility_of_element_located((By.XPATH, click_ok_path)))
                element = NBS.find_element(By.XPATH,click_ok_path)
                try:
                    element.click()
                except Exception as exc:
                    NBS.execute_script("arguments[0].click();", element)
                break
            except TimeoutException:
                print(f"Timeout waiting for click_ok_path, retry_number: {i}")
                #WebDriverWait(NBS,timeout).until(EC.element_to_be_clickable((By.XPATH, click_cancel_path)))
                WebDriverWait(NBS, timeout).until(EC.presence_of_element_located((By.XPATH, click_cancel_path)))
                WebDriverWait(NBS, timeout).until(EC.visibility_of_element_located((By.XPATH, click_cancel_path)))
                NBS.find_element(By.XPATH,click_cancel_path).click()
                NBS.go_to_home()
                time.sleep(3)
                #NBS.Sleep()
                #this wont work if we are not running the for loop to cycle through the queue,
                #comment out if not running the whole thing
                continue
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException for click_ok_path, trying again... retry_number: {i}")
            except NoSuchElementException:
                #click cancel and go back to home page to wait for more ELRs
                #WebDriverWait(NBS,timeout).until(EC.element_to_be_clickable((By.XPATH, click_cancel_path)))
                WebDriverWait(NBS, timeout).until(EC.presence_of_element_located((By.XPATH, click_cancel_path)))
                WebDriverWait(NBS, timeout).until(EC.visibility_of_element_located((By.XPATH, click_cancel_path)))
                NBS.find_element(By.XPATH,click_cancel_path).click()
                NBS.go_to_home()
                time.sleep(3)
                #NBS.Sleep()
                #this wont work if we are not running the for loop to cycle through the queue,
                #comment out if not running the whole thing
                continue
            time.sleep(1)
        
        #sort chronologically, oldest first
        for i in range(3):
            try:
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, submit_date_path)))
                NBS.find_element(By.XPATH, submit_date_path).click()
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, submit_date_path)))
                NBS.find_element(By.XPATH, submit_date_path).click()
                time.sleep(1)
                break
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException for chronological order, trying again... retry_number: {i}")
            except Exception as e:
                print(f"exception: {e} occurred for chronological order, trying again... retry_number: {i}")
        
        #Grab all ELRs in the queue to reference later. Grab the event ID so we can make sure that we
        #don't get stuck in a loop at the top of the queue if an ELR doesn't get cleared out of the queue
        
        #Grab the ELR table 
        for i in range(3):
            try:
                review_queue_table_path = '//*[@id="parent"]'
                html = NBS.find_element(By.XPATH, review_queue_table_path).get_attribute('outerHTML')
                soup = BeautifulSoup(html, 'html.parser')
                review_queue_table = pd.read_html(StringIO(str(soup)))[0]
                review_queue_table.fillna('', inplace = True)
                break
                #maybe change above '' to None
            except NoSuchElementException as e:
                print(f"No review_queue_table_path found, retrying {i}")
            except Exception as e:
                print(f"exception: {e} occurred for review_queue_table_path, trying again... retry_number: {i}") 

        #Check to see if we have looked at this ELR before by the local ID
        i = 0
        try:
            while review_queue_table["Local ID"].iloc[i] in reviewed_id_lookup:
                i += 1
        except IndexError:
            print("No IDs to review. Stopping...")
            break
        hist = dict()
        #grab the first local ID we haven't reviewed and append it to the list for later use 
        event_id = review_queue_table["Local ID"].iloc[i]
        reviewed_ids.append(event_id) 
        reviewed_id_lookup.add(event_id)
        action_offsets.append(len(what_do))
        hist[event_id] = []
        #identify the element that has the event id to be reviewed and navigate to that Lab Report
        event_id_text = str(event_id).strip()

        try:
            anc = NBS.find_element(By.XPATH, f"//td[contains(normalize-space(.),'{event_id_text}')]/../td/a")
        except NoSuchElementException:
            try:
                anc = NBS.find_element(By.XPATH, f"//font[contains(normalize-space(.),'{event_id_text}')]/../../td/a")
            except NoSuchElementException:
                raise NoSuchElementException(
                    f"Could not locate row anchor for event_id={event_id_text} using the recommended XPath sequence."
                )

        try:
            NBS.execute_script("arguments[0].scrollIntoView(true);", anc)
            anc.click()
            print(f"Opened event row using xpath for event_id={event_id_text}")
        except Exception as exc:
            print(f"Primary click failed for event row {event_id_text}: {exc}")
            try:
                NBS.execute_script("arguments[0].click();", anc)
                print(f"Opened event row via JS click for event_id={event_id_text}")
            except Exception as exc2:
                print(f"JS click also failed for event_id={event_id_text}: {exc2}")
                NBS.go_to_home()
                what_do.append("Unable to open event row")
                hist[event_id].append("Unable to open event row")
                continue

        # Wait for the event details page / patient file link to appear after opening the row.
        successful_click_xpath = None
        event_row_loaded = False
        event_row_wait_xpaths = [
            '//*[@id="Name"]',
            '//*[@id="Dob"]',
            '//*[@id="Sex"]',
            '//*[@id="doc3"]/div[1]/a[1]',
            '//*[@id="tabs0head1"]',
        ]
        for attempt in range(8):
            for check_xpath in event_row_wait_xpaths:
                if NBS.find_elements(By.XPATH, check_xpath):
                    event_row_loaded = True
                    print(f"Event row appeared with xpath: {check_xpath}")
                    break
            if event_row_loaded:
                break
            print(f"Waiting for event row to open after clicking, retry {attempt}")
            time.sleep(1)

        if not event_row_loaded:
            print(
                f"Event row did not open after clicking for event_id={event_id_text}."
            )
            print("No additional fallback XPath attempts configured; skipping event.")
            NBS.go_to_home()
            what_do.append("Event row did not open")
            hist[event_id].append("Event row did not open")
            continue

        if event_row_loaded:
            print(f"Event row confirmed open for event_id={event_id_text}")

        skip_patient = False
        pat_name_elem = None
        #check the patient name if it is a source patient skip, look for numbers in the name
        for i in range(3):
            try:
                pat_name_elem = NBS.find_element(By.XPATH, '//*[@id="Name"]')
                pat_name = pat_name_elem.text
                if bool(re.search(r'\d', pat_name)) or bool(re.search(r'SRC', pat_name)):
                    print("Source patient, skip")
                    print(f"incrementing what_do for index: {loop.n}")
                    skip_patient = True
                break
            except NoSuchElementException:
                print(f"No patient name found, retrying {i}")
                time.sleep(1)
            except Exception as e:
                print(f"exception: {e} occurred for source patient skip, trying again... retry_number: {i}")
                time.sleep(1)

        if pat_name_elem is None:
            print(f"Patient name element still missing after opening event row for event_id={event_id_text}; skipping.")
            NBS.go_to_home()
            what_do.append("Patient name not found")
            hist[event_id].append("Patient name not found")
            continue

        if skip_patient:
            NBS.go_to_home()
            what_do.append("Source patient, skip")
            print(f"eventid = {event_id} and action = {what_do}")
            hist[event_id].append("Source patient, skip")
            continue

        no_dob = False
        pat_dob = None
        for i in range(3):
            try:
                pat_dob_elem = NBS.find_element(By.XPATH, '//*[@id="Dob"]')
                pat_dob_text = pat_dob_elem.text.strip()
                matches = re.findall(r'\b\d{2}/\d{2}/\d{4}\b', pat_dob_text)
                if not matches:
                    no_dob = True
                    break
                pat_dob = datetime.strptime(matches[0], '%m/%d/%Y').date()
                break
            except NoSuchElementException:
                print(f"No patient DOB element found, retrying {i + 1}")
                time.sleep(1)
            except Exception as e:
                print(f"exception: {e} occurred reading patient DOB, retry_number: {i + 1}")
                time.sleep(1)

        if no_dob or pat_dob is None:
            NBS.go_to_home()
            what_do.append("No date of birth for patient, skipped")
            print(f"eventid = {event_id} and action = {what_do}")
            hist[event_id].append("No date of birth for patient, skipped")
            continue

        pat_gen = None
        for i in range(3):
            try:
                pat_gen_elem = NBS.find_element(By.XPATH, '//*[@id="Sex"]')
                pat_gen = pat_gen_elem.text
                break
            except NoSuchElementException:
                print(f"No patient sex found, retrying {i}")
                time.sleep(1)
            except Exception as e:
                print(f"exception: {e} occurred reading patient sex, retry_number: {i}")
                time.sleep(1)

        if pat_gen is None:
            NBS.go_to_home()
            what_do.append("No patient sex for patient, skipped")
            print(f"eventid = {event_id} and action = {what_do}")
            hist[event_id].append("No patient sex for patient, skipped")
            continue

        # Go to the patient file using the exact NBS path supplied for this site.
        patient_file_opened = False
        for i in range(3):
            try:
                timeout= NBS.wait_before_timeout + i*10
                patient_file_path = '//*[@id="doc3"]/form/div[1]/a[1]'
                WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, patient_file_path)))
                
                NBS.find_element(By.XPATH, patient_file_path).click()
                patient_file_opened = True
                break
            except TimeoutException:
                print(f"Timeout waiting for events tab, retry_number: {i}")
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException for events tab, trying again... retry_number: {i}")
            except Exception as e:
                print(f"exception: {e} occurred for events tab, trying again... retry_number: {i}")   

        if not patient_file_opened:
            print(f"Unable to open patient file for event_id={event_id_text}; skipping this ELR.")
            NBS.go_to_home()
            what_do.append("Unable to open patient file")
            hist[event_id].append("Unable to open patient file")
            continue

        #Wait for the patient file events tab to be available
        try:
            WebDriverWait(NBS, NBS.wait_before_timeout).until(
                EC.element_to_be_clickable((By.XPATH, '//*[@id="tabs0head1"]'))
            )
        except Exception as e:
            print(f"Unable to open patient file events tab for event_id={event_id_text}: {e}")
            NBS.go_to_home()
            what_do.append("Patient file events tab not available")
            hist[event_id].append("Patient file events tab not available")
            continue

        #Go to events tab
        for i in range(3):
            try:
                timeout= NBS.wait_before_timeout + i*10
                WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="tabs0head1"]')))
                NBS.find_element(By.XPATH, '//*[@id="tabs0head1"]').click()
                break
            except TimeoutException:
                print(f"Timeout waiting for events tab, retry_number: {i}")
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException for events tab, trying again... retry_number: {i}")
            except Exception as e:
                print(f"exception: {e} occurred for events tab, trying again... retry_number: {i}")
        
        # if inv_found:
        no_start_date = False
        no_start_date_ids = []
        investigation_table = NBS.read_investigation_table()
        date_value = False

        if investigation_table is not None and not investigation_table.empty:
            if "Condition" in investigation_table.columns:
                hep_investigation_table = investigation_table[
                    investigation_table["Condition"].fillna("").str.contains("hepatitis", case=False, na=False)
                ].copy()
            else:
                hep_investigation_table = pd.DataFrame(columns=investigation_table.columns)

            if not hep_investigation_table.empty and "Start Date" in hep_investigation_table.columns:
                hep_investigation_table["Start Date"] = pd.to_datetime(
                    hep_investigation_table["Start Date"], errors="coerce"
                )

                if hep_investigation_table["Start Date"].isna().any():
                    no_start_date = True
                    no_start_date_ids.append(event_id)
                    date_value = True
        else:
            inv_found = False
            existing_not_a_case = False

        if date_value:
            print("No start date for investigation")
            what_do.append("No start date for investigation")
            print(f"event_id: {event_id} and action: {what_do}")
            hist[event_id].append("No start date for investigation")
            NBS.go_to_home()
            continue
            
        #Navigate to the lab report to be processed using the Event ID from the patient page
        for i in range(3):
            try:
                lab_report_table_path = '//*[@id="lab1"]'
                lab_report_table = NBS.ReadTableToDF(lab_report_table_path)
                break
            except NoSuchElementException as e:
                print("No lab_report_table_path found")
            except TimeoutException:
                print(f"Timeout waiting for lab_report_table_path, retry_number: {i}")
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException lab_report_table_path, trying again... retry_number: {i}")
            except Exception as e:
                print(f"exception: {e} occurred lab_report_table_path, trying again... retry_number: {i}")
        
        lab_event_matches = re.findall(r'OBS\d+ME\d+', event_id)
        lab_event_id = None
        if lab_event_matches:
            lab_event_id = lab_event_matches[0]
        elif event_id in lab_report_table['Event ID'].astype(str).tolist():
            lab_event_id = event_id

        if lab_event_id is None:
            fallback_rows = lab_report_table[lab_report_table['Event ID'].astype(str).str.contains(re.escape(str(event_id)), na=False)]
            if not fallback_rows.empty:
                lab_event_id = fallback_rows['Event ID'].iloc[0]

        if lab_event_id is None:
            print(f"No matching lab Event ID found for event_id={event_id}; skipping this ELR.")
            NBS.go_to_home()
            continue

        lab_row = lab_report_table[lab_report_table['Event ID'] == lab_event_id]
        if lab_row.empty:
            print(f"Lab report row not found for Event ID: {lab_event_id}; skipping this ELR.")
            NBS.go_to_home()
            continue

        lab_index = int(lab_row.index.to_list()[0]) + 1

        if lab_index > 1:
            lab_path = f'/html/body/div[2]/form/div/table[4]/tbody/tr[2]/td/div[2]/table/tbody/tr/td/div[1]/div[5]/div/table/tbody/tr/td/table/tbody/tr[{lab_index}]/td[1]/a'
        else:
            lab_path = '/html/body/div[2]/form/div/table[4]/tbody/tr[2]/td/div[2]/table/tbody/tr/td/div[1]/div[5]/div/table/tbody/tr/td/table/tbody/tr/td[1]/a'

        for i in range(3):
            try:
                WebDriverWait(NBS, NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, lab_path)))
                NBS.find_element(By.XPATH, lab_path).click()
                break
            except TimeoutException:
                print("Timeout waiting for lab path link")
            except StaleElementReferenceException:
                print(f"StaleElementReferenceException lab_path, trying again... retry_number: {i}")
            except Exception as e:
                print(f"exception: {e} occurred lab_path, trying again... retry_number: {i}")
            
        #Grab alanine aminotransferase results in case we need to create an investigation
        alt_lab_table = lab_report_table[lab_report_table["Test Results"].str.contains("ALANINE|ALT|Alanine")]
        
        #sometime we don't have a collection date or report date, try collection date first then report date
        try:
            lab_elem_path = '//*[@id="bd"]/table[1]/tbody/tr[5]/td[1]/span[2]'
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, lab_elem_path)))
            lab_elem = NBS.find_element(By.XPATH, lab_elem_path)
            lab_date_text = lab_elem.text
            lab_date = datetime.strptime(lab_date_text, '%m/%d/%Y').date()
        except ValueError:
            lab_elem = NBS.find_element(By.XPATH, '//*[@id="bd"]/table[1]/tbody/tr[5]/td[2]/span[2]')
            lab_date_text = lab_elem.text
            lab_date = datetime.strptime(lab_date_text, '%m/%d/%Y').date()
        
        #make sure the patient is over 36 months old
        below_36_months = False
        age = lab_date - pat_dob
        if age.days < 1095:
            below_36_months = True
            below_36_months_ids.append(event_id)
            NBS.go_to_home()
            print("Patient is below 36 months, EOC assign to Field Epi as Hepatitis C, Perinatal")
            what_do.append("Patient is below 36 months, EOC assign to Field Epi as Hepatitis C, Perinatal")
            print(f"eventid = {event_id} and action = {what_do}")
            hist[event_id].append("Patient is below 36 months, EOC assign to Field Epi as Hepatitis C, Perinatal")
            continue
        
        no_collection_date = False
        current_year = datetime.today().year
        #lab_report_table['Date Collected'] = pd.to_datetime(lab_report_table['Date Collected'], format="%m/%d/%Y %I:%M %p", errors='coerce')
        lab_report_table['Date Received'] = pd.to_datetime(lab_report_table['Date Received'], format="%m/%d/%Y %I:%M %p", errors='coerce')
        missing_collection_date = lab_report_table['Date Collected'].astype(str).str.strip().isin(
            ["No Date", "None", "NaT", "nat", ""]
        )
        received_this_year = (
            lab_report_table['Date Received'].notna()
            & lab_report_table['Date Received'].dt.year.eq(current_year)
        )
        if (missing_collection_date & received_this_year).any():
            no_collection_date = True
            no_collection_date_ids.append(event_id)
            print("No date collected for lab report")
            what_do.append("No date collected for lab report")
            print(f"eventid = {event_id} and action = {what_do}")
            hist[event_id].append("No date collected for lab report")
            NBS.go_to_home()
            continue

        alt_lab = None
        #We only care about the highest alanine aminotransferase result that has the highest result within a +- 3 month interval
        if len(alt_lab_table) >= 1:
            try:
                alt_lab_table['Date Collected'] = pd.to_datetime(alt_lab_table['Date Collected'])
                keep = (alt_lab_table["Date Collected"] <= lab_date  + pd.DateOffset(months=3)) & (alt_lab_table["Date Collected"] >= lab_date - pd.DateOffset(months=3))
                alt_lab_table = alt_lab_table[keep]
                #need to make sure the first number is always the result. pretty sure it is
                alt_lab_table["num_res"] = alt_lab_table['Test Results'].str.extract(r'(\d+)').astype(int)
                alt_lab = alt_lab_table[alt_lab_table.index == alt_lab_table["num_res"].idxmax()]
            except ValueError:
                try:
                    alt_lab_table['Date Received'] = pd.to_datetime(alt_lab_table['Date Received'])
                    keep = (alt_lab_table["Date Received"] <= lab_date  + pd.DateOffset(months=3)) & (alt_lab_table["Date Received"] >= lab_date - pd.DateOffset(months=3))
                    alt_lab_table = alt_lab_table[keep]
                    #need to make sure the first number is always the result. pretty sure it is
                    alt_lab_table["num_res"] = alt_lab_table['Test Results'].str.extract(r'(\d+)').astype(int)
                    alt_lab = alt_lab_table[alt_lab_table.index == alt_lab_table["num_res"].idxmax()]
                except ValueError:
                    pass
        
        #grab date reported to public health from lab report
        #WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="NBS_LAB201"]')))
        #PH_report = NBS.find_element(By.XPATH, '//*[@id="NBS_LAB201"]')
        WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="bd"]/table[1]/tbody/tr[5]/td[3]/span[2]')))
        PH_report = NBS.find_element(By.XPATH, '//*[@id="bd"]/table[1]/tbody/tr[5]/td[3]/span[2]')
        PH_report_date_text = PH_report.text
        PH_report_date = datetime.strptime(PH_report_date_text, '%m/%d/%Y').date()
        
        time.sleep(3)
        
        #Read the ELR into a dataframe
        resulted_test_path = '//*[@id="RESULTED_TEST_CONTAINER"]/tbody/tr[1]/td/table'
        resulted_test_table = NBS.ReadTableToDF(resulted_test_path)
        #Drop message/comment rows (blank test name, or a Quest "... Message" narrative row) so a single test is not misread as a multi-test panel
        if resulted_test_table is not None and "Resulted Test" in resulted_test_table.columns:
            rt = resulted_test_table["Resulted Test"].astype(str).str.strip()
            resulted_test_table = resulted_test_table[(rt != "") & (~rt.str.contains("Message", case=False, na=False))].reset_index(drop=True)

        #Process the ELR so that it is easier to go through the logic trees for Hepatitis B and C ELRs
        test_type = None
        mark_reviewed = False
        create_inv = False
        update_status = False
        associate = False
        send_alt_email = False
        send_inv_email = False
        condition = None
        update_inv_type = False
        not_a_case = False
        acute_inv = None
        chronic_inv = None
        Genotype_test = None
        genotype = None
        Hep_inv_assign = False
        Female_handled_epi = False
        hep_c_rna_result_comments = ""
        hepb_dna_result_comments = ""
        caseless_assign = False
        perinatal_inv = False
        NBS.incomplete_address_log = []
        NBS.incomplete_address = False
        peri_inv = False
        send_peri_email = False

            
        if len(resulted_test_table) == 2:
            test_condition, test_type = get_test_condition(resulted_test_table, test_type)
            if test_condition == "Hepatitis B":
                #check for ELRs that have two Hep B tests, if so only look at the antigen test
                #antibody
                search_term1 = "HBV Ab|HBV AB|HBV IgG|HBV IgM|HBV ANTIBODY|HBV Antibody|HBV antibody|HBV IGG|HBV IgG"
                search_term2 = "Hepatitis B Ab|Hepatitis B AB|Hepatitis B IgG|Hepatitis B IgM|Hepatitis B ANTIBODY|Hepatitis B Antibody|Hepatitis B antibody|Hepatitis B IGG|Hepatitis B IgG"
                resulted_test_table_A = resulted_test_table[resulted_test_table["Resulted Test"].str.contains(f"{search_term1}|{search_term2}")]
                if len(resulted_test_table_A) == 2:
                    resulted_test_table = resulted_test_table_A.iloc[[0]]
                
                # antigen
                search_term1 = "HBV Ag|HBV AG|HBV ANTIGEN|HBV Antigen|HBV antigen|HBV SURFACE AG"
                search_term2 = "Hepatitis B Ag|Hepatitis B AG|Hepatitis B ANTIGEN|Hepatitis B Antigen|Hepatitis B antigen|HBV SURFACE AG"
                resulted_test_table_B = resulted_test_table[resulted_test_table["Resulted Test"].str.contains(f"{search_term1}|{search_term2}")]
                if len(resulted_test_table_B) == 2:
                    resulted_test_table = resulted_test_table_B.iloc[[0]]
                
                # DNA
                search_term1 = "HBV DNA"
                search_term2 = "Hepatitis B DNA"
                resulted_test_table_C = resulted_test_table[resulted_test_table["Resulted Test"].str.contains(f"{search_term1}|{search_term2}")]
                if len(resulted_test_table_C) == 2:
                    hepb_dna_result_comments = " ".join(
                        resulted_test_table_C["Result Comments"].fillna("").astype(str).str.strip()
                    )
                    resulted_test_table = resulted_test_table_C.iloc[[0]]
            elif test_condition == "Hepatitis C":
                #Some Hep C RNA tests have base 10 and log 10 values, we only need one. 
                #Some tests have both Hep C RNA and Genotype. Use the RNA for the workflows, save the genotype in case an investigation needs to be created.
                resulted_test_table_D = resulted_test_table[resulted_test_table["Resulted Test"].str.contains("HCV RNA|Hepatitis C RNA |HEPATITIS C RNA")]
                if len(resulted_test_table_D) == 2:
                    hep_c_rna_result_comments = " ".join(
                        resulted_test_table_D["Result Comments"].fillna("").astype(str).str.strip()
                    )
                    resulted_test_table = resulted_test_table_D.iloc[[0]]
                search_term1 = "HCV Ab|HCV AB|HCV IgG|HCV IgM|HCV ANTIBODY|HCV Antibody|HCV antibody|HCV IGG|HCV IgG"
                search_term2 = "Hepatitis C Ab|Hepatitis C AB|Hepatitis C IgG|Hepatitis C IgM|Hepatitis C ANTIBODY|Hepatitis C Antibody|Hepatitis C antibody|Hepatitis C IGG|Hepatitis C IgG"  
                
                resulted_test_table_E = resulted_test_table[resulted_test_table["Resulted Test"].str.contains(f"{search_term1}|{search_term2}")]
                if len(resulted_test_table_E) == 2:
                    resulted_test_table = resulted_test_table_E.iloc[[0]]
                
            
        # If only one test remains, clean up the test name and categorize it
        if len(resulted_test_table) == 1:        # Clean up test name
            test_condition, test_type = get_test_condition(resulted_test_table, test_type)
            
            existing_investigations = None
            if type(investigation_table) == pd.core.frame.DataFrame:
                existing_investigations = investigation_table[investigation_table["Condition"].str.contains(test_condition)]
                existing_investigations = existing_investigations[existing_investigations["Case Status"].str.contains("Confirmed|Probable")]
                
                if len(existing_investigations) >= 1:
                    inv_found = True
                    #Sometimes the C is capitalised in chronic investigations and sometimes 
                    #it is not so we are just going to look for "hronic" to avoid it
                    chronic_inv = existing_investigations[existing_investigations["Condition"].str.contains("hronic")]
                    acute_inv = existing_investigations[existing_investigations["Condition"].str.contains("acute")]
                    perinatal_inv = existing_investigations[existing_investigations["Condition"].str.contains("perinatal")]
                    #try:
                    if len(acute_inv) >= 1:
                        inv_date = acute_inv['Start Date'].iloc[0]
                        inv_date = inv_date.date()
                        #get difference in time between lab result and time from investigation
                        time_diff = lab_date - inv_date
                        diff_days = time_diff.days
                #except:
                    if len(chronic_inv) >= 1:
                        inv_date = chronic_inv['Start Date'].iloc[0]
                        inv_date = inv_date.date()
                        time_diff = lab_date - inv_date
                        diff_days = time_diff.days
                    
                    if len(existing_investigations.loc[existing_investigations['Case Status'] == 'Not a Case']) > 0:
                        existing_not_a_case = True
                    else:
                        existing_not_a_case = False
                else:
                        NBS.existing_investigation_index = None
                        inv_found = False
                        existing_not_a_case = False
            else:
                    inv_found = False
                    existing_not_a_case = False
            
            #if there is more than one probable/confirmed of the same investigation, skip over the ELR and send an email
            #chronic_inv.loc[chronic_inv.index.repeat(2)]
            if acute_inv is not None and chronic_inv is not None:
                if len(acute_inv) > 1:
                    if len(np.unique(acute_inv.Condition)) == 1 and len(acute_inv[acute_inv["Case Status"].str.contains("Probable|Confirmed")]) >=2:
                        send_inv_email = True
                        send_inv_email_ids.append(event_id)
                        NBS.go_to_home()
                        print("More than one acute investigation of the same condition")
                        what_do.append("Multiple Investigations of same condition")
                        print(f"eventid = {event_id} and action = {what_do}")
                        hist[event_id].append("Multiple Investigations of same condition")
                        continue  
                if len(chronic_inv) > 1:
                    if len(np.unique(chronic_inv.Condition)) == 1 and len(chronic_inv[chronic_inv["Case Status"].str.contains("Probable|Confirmed")]) >=2:
                        send_inv_email = True
                        send_inv_email_ids.append(event_id)
                        NBS.go_to_home()
                        print("More than one chronic investigation of the same condition")
                        what_do.append("Multiple Investigations of same condition")
                        print(f"eventid = {event_id} and action = {what_do}")
                        hist[event_id].append("Multiple Investigations of same condition")
                        continue

            
            #added by V to check if result contains presumptive then it should be mark as reviewed
            #if resulted_test_table["Coded Result / Organism Name"].astype(str).str.contains("Presumptive| presumptive").iloc[0] or resulted_test_table["Text Result"].astype(str).str.contains("Presumptive| presumptive").iloc[0] or resulted_test_table["Numeric Result"].astype(str).str.contains("Presumptive| presumptive").iloc[0]:
            if resulted_test_table["Text Result"].astype(str).str.contains("Presumptive| presumptive").iloc[0] :
                mark_reviewed = True
                print("Presumptive result, mark as reviewed")

            elif resulted_test_table["Text Result"].astype(str).str.contains("tnp|test not performed|TNP|TEST NOT PERFORMED|Test Not Performed").iloc[0]:
                mark_reviewed = True
                print("test not performed case")
                
            ###Hepatitis A###
            elif test_condition == "Hepatitis A":
                if test_type == "Antibody" and "igm" not in str(resulted_test_table["Resulted Test"]).lower():
                    mark_reviewed = True
                elif test_type == "Antibody" and  "igm" in str(resulted_test_table["Resulted Test"]).lower() and (resulted_test_table["Coded Result / Organism Name"].str.contains("Neg|NEG|neg|See Below|UNDETECTED|Undetected|undetected|Non-Reactive|NON-REACTIVE|NOT DETECTED|Not Detected").any()):
                    mark_reviewed = True
                elif test_type == "Antibody" and "igm" in str(resulted_test_table["Resulted Test"]).lower() and (resulted_test_table["Coded Result / Organism Name"].str.contains("POS|Positive|POSITIVE|Reactive|REACTIVE|Detected|DETECTED").any()):
                    Hep_inv_assign=True
                    Hep_inv_assign_ids.append(event_id)
                    print("Hepatitis A, Leave for field epi follow up.")
                    what_do.append("Hepatitis A, Leave for field epi follow up.")
                    print(f"eventid = {event_id} and action = {what_do}")
                    hist[event_id].append("Hepatitis A, Leave for field epi follow up.")
                    NBS.go_to_home()
                    continue
                elif test_type == "Antibody":
                    mark_reviewed = True
                else:
                    print("Hepatitis A, skip")
                    what_do.append("Hepatitis A, skip")
                    print(f"eventid = {event_id} and action = {what_do}")
                    hist[event_id].append("Hepatitis A, skip")
                    NBS.go_to_home()
                    continue
            
            ###Hepatitis C Antibody test logic###
            elif test_condition == "Hepatitis C" and test_type == "Antibody":
                if inv_found:
                    age = lab_date - pat_dob
                    if age.days < 1095:
                        #If there is an existing perinatal investigation we are going to leave the ELR alone.
                        perinatal_inv = existing_investigations[existing_investigations["Condition"].str.contains("perinatal")]
                        if len(perinatal_inv) >= 1 or len(existing_investigations.loc[existing_investigations['Case Status'] == 'Not a Case']) > 0:
                            mark_reviewed = True
                    elif len(existing_investigations) is None:
                        print("Patient has a perinatal investigation, leave for an epi")
                        perinatal_inv = True
                        perinatal_inv_ids.append(event_id)
                        what_do.append("Patient has a perinatal investigation, leave for an epi")
                        print(f"eventid = {event_id} and action = {what_do}")
                        hist[event_id].append("Patient has a perinatal investigation, leave for an epi")
                        NBS.go_to_home()
                        continue
    
                case_less_than_not_detected = resulted_test_table["Coded Result / Organism Name"].astype(str).str.contains("<").iloc[0] or resulted_test_table["Text Result"].astype(str).str.contains("<").iloc[0] or resulted_test_table["Numeric Result"].astype(str).str.contains("<").iloc[0] and bool(resulted_test_table['Result Comments'].str.contains("not detected|Not Detected").any())
                if case_less_than_not_detected or (any(x in str(resulted_test_table["Coded Result / Organism Name"]).lower() for x in ["pos", "positive", "reactive", "detected"]) or any(x in str(resulted_test_table["Text Result"]).lower() for x in ["pos", "positive", "reactive", "detected"])) and ("non-reactive" not in resulted_test_table["Text Result"].iloc[0].lower() and "non reactive" not in resulted_test_table["Text Result"].iloc[0].lower() and "non-reactive" not in resulted_test_table["Coded Result / Organism Name"].iloc[0].lower() and "non reactive" not in resulted_test_table["Coded Result / Organism Name"].iloc[0].lower() and "non-reactive" not in resulted_test_table["Coded Result / Organism Name"].iloc[0].lower() and "non-reactive" not in resulted_test_table["Text Result"].iloc[0].lower()): 
                    #grab all negative RNA\Genotype labs within a year, but not after
                    Gen_rna_lab = lab_report_table[lab_report_table["Test Results"].str.contains("Gen|RNA")]
                    Gen_rna_lab = Gen_rna_lab[Gen_rna_lab["Test Results"].str.contains("HEPATITIS C|HCV|Hepatitis C")]
                    try:
                        Gen_rna_lab["Date Collected"] = pd.to_datetime(Gen_rna_lab["Date Collected"]).dt.date
                        #Gen_rna_lab = Gen_rna_lab[Gen_rna_lab["Date Collected"]<=lab_date]
                        Gen_rna_lab = Gen_rna_lab[Gen_rna_lab["Date Collected"]>=lab_date]
                    except (DateParseError, ValueError):
                        Gen_rna_lab["Date Received"] = pd.to_datetime(Gen_rna_lab["Date Received"]).dt.date
                        #Gen_rna_lab = Gen_rna_lab[Gen_rna_lab["Date Received"]<=lab_date]
                        Gen_rna_lab = Gen_rna_lab[Gen_rna_lab["Date Received"]>=lab_date]
                    
                    
                    year = int(datetime.today().strftime("%Y"))
                    mmwr_week = Week(year, 1)
                    
                    #put space in front to avoid grabbing tests that have the results in the reference range
                    Neg_Gen_rna_lab = Gen_rna_lab[Gen_rna_lab["Test Results"].str.contains("Neg|NEG|neg|See Below|UNDETECTED|Undetected|negative|undetected| Non-Reactive| NON-REACTIVE| NOT DETECTED| Not Detected", case = False)] 
                    #grab all negative genotype or RNA tests to use as an index to find all positive genotype or RNA tests
                    Pos_Gen_rna_lab = Gen_rna_lab.drop(Neg_Gen_rna_lab.index)
                    Neg_Gen_rna_lab["Date Collected"] = pd.to_datetime(Neg_Gen_rna_lab["Date Collected"]).dt.date
                    Neg_Gen_rna_lab = Neg_Gen_rna_lab[Neg_Gen_rna_lab["Date Collected"]>mmwr_week.startdate()]
                    
                    #grab all negative labs within a year, add a space for the name so it doesn't trigger on the reference range
                    if lab_report_table['Test Results'].str.contains("Reference Range", case=False, na=False).any():
                        Neg_lab = lab_report_table[lab_report_table["Test Results"].str.contains(" Neg|NEG|neg|negative|Not Detected| NOT DETECTED| UNDETECTED| Undetected| undetected",case = False) & ~lab_report_table['Test Results'].str.contains("Reference Range", case=False, na=False)]
                    else:
                        Neg_lab = lab_report_table[lab_report_table["Test Results"].str.contains(" Neg|NEG|neg|negative|Not Detected| NOT DETECTED| UNDETECTED| Undetected| undetected",case = False)]
                    Neg_lab = Neg_lab[Neg_lab["Test Results"].str.contains("HEPATITIS C|HCV|Hepatitis C")]
                    Neg_lab["Date Collected"].replace('No Date', pd.NA, inplace=True)
                    #Neg_lab["Date Collected"] = pd.to_datetime(Neg_lab["Date Collected"]).dt.date
                    Neg_lab["Date Collected"] = pd.to_datetime(Neg_lab["Date Collected"])
                    cutoff_date = datetime.today() - relativedelta(years=1)
                    Neg_lab = Neg_lab[Neg_lab["Date Collected"]>cutoff_date]
                    #check investigation status
                    if chronic_inv is not None and acute_inv is not None:    
                        if len(chronic_inv) > 0 and chronic_inv["Case Status"].str.contains("Probable").any() or chronic_inv["Case Status"].str.contains("Confirmed").any():
                            mark_reviewed = True
                        elif len(acute_inv) > 0 and "Probable" in acute_inv["Case Status"].values or "Confirmed" in acute_inv["Case Status"].values:
                            mark_reviewed = True
                        elif len(chronic_inv)> 0 and chronic_inv["Case Status"].str.contains("Not a Case").any() or len(acute_inv) > 0 and acute_inv["Case Status"].str.contains("Not a Case").any():
                            mark_reviewed = True
                    elif len(Neg_Gen_rna_lab) >= 1:
                        mark_reviewed = True
                    elif len(Pos_Gen_rna_lab) == 0:
                        if alt_lab is not None:    
                            if alt_lab["num_res"].iloc[0] <= 200 and len(Neg_lab) == 0: 
                                create_inv = True
                                condition = 'Hepatitis C, chronic'
                            else:
                                #condition = "Hepatitis C, acute"
                                Hep_inv_assign = True
                                Hep_inv_assign_ids.append(event_id)
                                print("Hepatitis C, acute investigation to be assigned out")
                                what_do.append("Hepatitis C, acute investigation to be assigned out")
                                print(f"eventid = {event_id} and action = {what_do}")
                                hist[event_id].append("Hepatitis C, acute investigation to be assigned out")
                                NBS.go_to_home()
                                continue
                        else:
                            create_inv = True
                            condition = "Hepatitis C, chronic"
                    elif len(Pos_Gen_rna_lab) > 0:
                            print("Skip, Previous positive RNA/Genotype. Should already have investigation created")
                            what_do.append("Skip, Previous positive RNA/Genotype. Should already have investigation created")
                            print(f"eventid = {event_id} and action = {what_do}")
                            hist[event_id].append("Skip, Previous positive RNA/Genotype. Should already have investigation created")
                            NBS.go_to_home()
                            continue
                else:
                    #Mark as reviewed
                    mark_reviewed = True
            
            ###Hepatitis C RNA/Genotype logic###
            elif test_condition == "Hepatitis C" and test_type in ("RNA", "DNA", "Genotype"):
                if inv_found:
                    age = lab_date - pat_dob
                    if len(perinatal_inv) > 1:
                        if age.days < 1095:
                            hep_c_rna = lab_report_table['Test Results'].lower().str.contains("hepatitis C|hcv|hep c").any() and lab_report_table['Test Results'].lower().str.contains("genotype|rna").any() and lab_report_table['Test Results'].lower().str.contains("positive|pos|reactive|detected").any()
                            if hep_c_rna:
                                create_inv = True
                                condition = "Hepatitis C, chronic"
                                peri_inv = True
                                send_peri_email == True
                            else:
                                mark_reviewed = True
                        else:
                            if len(perinatal_inv)==1 and existing_investigations[existing_investigations["Case Status"].str.contains("Confirmed")]:
                                mark_reviewed = True
                            elif len(perinatal_inv)==1 and existing_investigations[existing_investigations["Case Status"].str.contains("Not a Case")]:
                                if hep_c_rna:
                                    print("Patient has a perinatal investigation, leave for an epi")
                                    perinatal_inv = True
                                    perinatal_inv_ids.append(event_id)
                                    what_do.append("Patient has a perinatal investigation, leave for an epi")
                                    print(f"eventid = {event_id} and action = {what_do}")
                                    hist[event_id].append("Patient has a perinatal investigation, leave for an epi")
                                    NBS.go_to_home()
                                    continue
                                else:
                                    mark_reviewed = True

                case_less_than_not_detected = resulted_test_table["Coded Result / Organism Name"].astype(str).str.contains("<").iloc[0] or resulted_test_table["Text Result"].astype(str).str.contains("<").iloc[0] or resulted_test_table["Numeric Result"].astype(str).str.contains("<").iloc[0] and bool(resulted_test_table['Result Comments'].str.contains("not detected|Not Detected").any()) # if < in result, comments should say not detected
                num_res = False
                numeric_less_than_with_comments = False
                if type(resulted_test_table["Numeric Result"].iloc[0]) == str  and resulted_test_table["Numeric Result"].iloc[0] != "" and bool(re.search(r'\d', resulted_test_table["Numeric Result"].iloc[0])):
                    if resulted_test_table["Numeric Result"].str.extract(r'(\d+)').astype(int).iloc[0,0] > 0:
                        num_res = True
                elif type(resulted_test_table["Text Result"].iloc[0]) == str  and resulted_test_table["Text Result"].iloc[0] != "" and bool(re.search(r'\d', resulted_test_table["Text Result"].iloc[0])):
                    if resulted_test_table["Text Result"].str.extract(r'(\d+)').astype(int).iloc[0,0] > 0:
                        num_res = True
                elif type(resulted_test_table["Coded Result / Organism Name"].iloc[0]) == str  and resulted_test_table["Coded Result / Organism Name"].iloc[0] != "" and bool(re.search(r'\d', resulted_test_table["Coded Result / Organism Name"].iloc[0])):
                    if resulted_test_table["Coded Result / Organism Name"].str.extract(r'(\d+)').astype(int).iloc[0,0] > 0:
                        num_res = True
                elif type(resulted_test_table["Numeric Result"].iloc[0]) == np.int64:
                    if int(resulted_test_table["Numeric Result"].iloc[0])  > 0:
                        num_res = True
                elif type(resulted_test_table["Text Result"].iloc[0]) == np.int64:
                    if int(resulted_test_table["Text Result"].iloc[0])  > 0:
                        num_res = True
                elif type(resulted_test_table["Numeric Result"].iloc[0]) == np.float64:
                    if int(resulted_test_table["Numeric Result"].iloc[0])  > 0:
                        num_res = True
                elif type(resulted_test_table["Text Result"].iloc[0]) == np.float64:
                    if int(resulted_test_table["Text Result"].iloc[0])  > 0:
                        num_res = True
                elif type(resulted_test_table["Numeric Result"].iloc[0]) == float:
                    if int(resulted_test_table["Numeric Result"].iloc[0])  > 0:
                        num_res = True
                elif type(resulted_test_table["Text Result"].iloc[0]) == float:
                    if int(resulted_test_table["Text Result"].iloc[0])  > 0:
                        num_res = True
                elif type(resulted_test_table["Numeric Result"].iloc[0]) == int:
                    if int(resulted_test_table["Numeric Result"].iloc[0])  > 0:
                        num_res = True
                elif type(resulted_test_table["Text Result"].iloc[0]) == int:
                    if int(resulted_test_table["Text Result"].iloc[0])  > 0:
                        num_res = True
                elif resulted_test_table["Coded Result / Organism Name"].iloc[0] == "Detected":
                    num_res = True
                else:
                    num_res = False
                numeric_result = str(resulted_test_table["Numeric Result"].iloc[0]).strip()
                if "<" in numeric_result and re.search(r"\d", numeric_result):
                    current_comments = resulted_test_table["Result Comments"].fillna("").astype(str).str.strip()
                    comments_present = bool(hep_c_rna_result_comments.strip()) or current_comments.ne("").any()
                    if not comments_present:
                        caseless_assign_ids.append(event_id)
                        print("Hepatitis C RNA numeric result has < and no comments; leave for Epi manual review")
                        what_do.append("Hepatitis C RNA numeric result has < and no comments; leave for Epi manual review")
                        hist[event_id].append("Hepatitis C RNA numeric result has < and no comments; leave for Epi manual review")
                        NBS.go_to_home()
                        continue
                    num_res = True
                    case_less_than_not_detected = False
                    numeric_less_than_with_comments = True
                #grab negative labs within the last year, put a space for the name so that we don't grab the reference range by accident
                Neg_lab = lab_report_table[lab_report_table["Test Results"].str.contains(" Neg| NEG| Not Detected| NOT DETECTED| UNDETECTED| not detected| Undetected| undetected")]       
                Neg_lab = Neg_lab[Neg_lab["Test Results"].str.contains("HEPATITIS C|HCV|Hepatitis C")]
                #Neg_lab["Date Collected"] = pd.to_datetime(Neg_lab["Date Collected"]).dt.date
                Neg_lab["Date Collected"] = (Neg_lab["Date Collected"].replace("No Date", None))
                Neg_lab["Date Collected"] = pd.to_datetime(Neg_lab["Date Collected"],format="%m/%d/%Y",errors="coerce").dt.date
                Neg_lab = Neg_lab[Neg_lab["Date Collected"]>lab_date-relativedelta(years=1)]
                if not numeric_less_than_with_comments and (case_less_than_not_detected or (any(x in str(resulted_test_table["Coded Result / Organism Name"]).lower() for x in ["undetected", "negative", "unable", "not detected" ])  or any(x in str(resulted_test_table["Text Result"]).lower() for x in ["undetected", "negative", "unable", "not detected"]) or any(x in str(resulted_test_table["Result Comments"]) for x in ["HCV RNA Not Detected"]))): 
                    if acute_inv is not None and chronic_inv is not None: 
                        year = int(datetime.today().strftime("%Y"))
                        mmwr_week = Week(year, 1)
                        hep_c_ab = lab_report_table['Test Results'].str.contains("Hepatitis C|HEPATITIS C|HCV|Hep C").any() and lab_report_table['Test Results'].str.contains("Ab|AB|ANTIBODY|Antibody|antibody").any()
                        if len(acute_inv) > 0 and hep_c_ab and inv_date > mmwr_week.startdate() and test_type == "RNA" and "Probable" in acute_inv["Case Status"].values:
                            update_status = True
                            not_a_case = True
                            associate = True
                        elif len(chronic_inv) > 0 and hep_c_ab and inv_date > mmwr_week.startdate() and test_type == "RNA" and "Probable" in chronic_inv["Case Status"].values:
                            update_status = True
                            not_a_case = True
                            associate = True
                        else:
                            mark_reviewed = True
                    else:
                        mark_reviewed = True
                elif not case_less_than_not_detected or ("Not Detected" not in resulted_test_table["Coded Result / Organism Name"].values and "Below threshold" not in resulted_test_table["Coded Result / Organism Name"].values and "Not Detected" not in resulted_test_table["Text Result"].values and "Below threshold" not in resulted_test_table["Text Result"].values and "Unable" not in resulted_test_table["Text Result"].values and "Unable" not in resulted_test_table["Coded Result / Organism Name"].values and "HCV RNA Not Detected" not in resulted_test_table["Result Comments"].values and num_res):
                    if chronic_inv is not None and acute_inv is not None:
                        if len(chronic_inv) > 0 and "Confirmed" in chronic_inv["Case Status"].values:
                            #Mark as reviewed
                            mark_reviewed = True
                        elif len(chronic_inv) > 0 and "Probable" in chronic_inv["Case Status"].values:
                            #update investigation to confirmed
                            update_status = True
                        elif len(acute_inv) > 0 and "Confirmed" in acute_inv["Case Status"].values and diff_days < 365:
                            #Mark as reviewed
                            mark_reviewed = True
                        elif len(acute_inv) > 0 and "Confirmed" in acute_inv["Case Status"].values and diff_days >= 365:  
                            create_inv = True
                            condition = "Hepatitis C, chronic"
                        elif len(acute_inv) > 0 and "Probable" in acute_inv["Case Status"].values and diff_days < 365:
                            #update investigation to confirmed
                            update_status = True
                        elif len(acute_inv) > 0 and "Probable" in acute_inv["Case Status"].values and diff_days >= 365:
                            create_inv = True
                            condition = "Hepatitis C, chronic"
                    else:
                        if alt_lab is not None:
                            if alt_lab["num_res"].iloc[0] <= 200 and len(Neg_lab) == 0: 
                                create_inv = True
                                condition = 'Hepatitis C, chronic'
                            else:
                                #condition = "Hepatitis C, acute"
                                Hep_inv_assign = True
                                Hep_inv_assign_ids.append(event_id)
                                print("Hepatitis C, acute investigation to be assigned out")
                                what_do.append("Hepatitis C, acute investigation to be assigned out")
                                print(f"eventid = {event_id} and action = {what_do}")
                                hist[event_id].append("Hepatitis C, acute investigation to be assigned out")
                                NBS.go_to_home()
                                continue
                        else:
                            create_inv = True
                            condition = "Hepatitis C, chronic"
                else:
                    #Mark as reviewed
                    mark_reviewed = True
                #putting this here to override above logic since it won't catch 
                #ambiguous results
                if "See Below" in resulted_test_table["Text Result"].values:
                    print("Do nothing") 
                    what_do.append("Skip, ambiguous result")
                    print(f"eventid = {event_id} and action = {what_do}")
                    hist[event_id].append("Skip, ambiguous result")
                    mark_reviewed = False
                    NBS.go_to_home()
                    continue
            
            #########Hep_B logic#########
                    
            elif test_condition == "Hepatitis B":
                if inv_found:
                    #If there is an existing perinatal investigation we are going to leave the ELR alone.
                    perinatal_inv = existing_investigations[existing_investigations["Condition"].str.contains("perinatal")]
                    if len(perinatal_inv) >= 1:
                        print("Patient has a perinatal investigation, leave for an epi")
                        what_do.append("Patient has a perinatal investigation, leave for an epi")
                        print(f"eventid = {event_id} and action = {what_do}")
                        hist[event_id].append("Patient has a perinatal investigation, leave for an epi")
                        NBS.go_to_home()
                        continue
                if test_type == "Antigen" and resulted_test_table["Result Comments"].str.contains("To be confirmed by Neutralization Assay").any():
                    mark_reviewed = True
                numeric_result = str(resulted_test_table["Numeric Result"].iloc[0]).strip()
                numeric_less_than_with_comments = False
                if test_type == "DNA" and "<" in numeric_result and re.search(r"\d", numeric_result):
                    current_comments = resulted_test_table["Result Comments"].fillna("").astype(str).str.strip()
                    comments_present = bool(hepb_dna_result_comments.strip()) or current_comments.ne("").any()
                    if not comments_present:
                        caseless_assign_ids.append(event_id)
                        print("Hepatitis B DNA numeric result has < and no comments; leave for Epi manual review")
                        what_do.append("Hepatitis B DNA numeric result has < and no comments; leave for Epi manual review")
                        hist[event_id].append("Hepatitis B DNA numeric result has < and no comments; leave for Epi manual review")
                        NBS.go_to_home()
                        continue
                    numeric_less_than_with_comments = True
                case_less_than_not_detected = resulted_test_table["Coded Result / Organism Name"].astype(str).str.contains("<").iloc[0] or resulted_test_table["Text Result"].astype(str).str.contains("<").iloc[0] or resulted_test_table["Numeric Result"].astype(str).str.contains("<").iloc[0] and bool(resulted_test_table['Result Comments'].str.contains("not detected", case=False).any())
                
                if not numeric_less_than_with_comments and (case_less_than_not_detected or ("not detected" in str(resulted_test_table["Coded Result / Organism Name"].iloc[0]).lower() or "below threshold" in str(resulted_test_table["Coded Result / Organism Name"].iloc[0]).lower() or "not detected" in str(resulted_test_table["Text Result"].iloc[0]).lower() or "below threshold" in str(resulted_test_table["Text Result"].iloc[0]).lower() or "unable" in str(resulted_test_table["Text Result"].iloc[0]).lower() or "unable" in str(resulted_test_table["Coded Result / Organism Name"].iloc[0]).lower() or "not detected" in str(resulted_test_table["Text Result"].iloc[0]).lower() or "undetected" in str(resulted_test_table["Text Result"].iloc[0]).lower() or "undetected" in str(resulted_test_table["Coded Result / Organism Name"].iloc[0]).lower() or "undetected" in str(resulted_test_table["Numeric Result"].iloc[0]).lower() or "negative" in str(resulted_test_table["Coded Result / Organism Name"].iloc[0]).lower() or "negative" in str(resulted_test_table["Numeric Result"].iloc[0]).lower() or "non-reactive" in str(resulted_test_table["Coded Result / Organism Name"].iloc[0]).lower() or "non-reactive" in str(resulted_test_table["Numeric Result"].iloc[0]).lower() or "non-reactive" in str(resulted_test_table["Text Result"].iloc[0]).lower() or "neg" in str(resulted_test_table["Coded Result / Organism Name"].iloc[0]).lower() or "neg" in str(resulted_test_table["Numeric Result"].iloc[0]).lower() or "neg" in str(resulted_test_table["Text Result"].iloc[0]).lower() or "non-reactive" in str(resulted_test_table["Coded Result / Organism Name"].iloc[0]).lower() or "non-reactive" in str(resulted_test_table["Numeric Result"].iloc[0]).lower() or "non-reactive" in str(resulted_test_table["Text Result"].iloc[0]).lower())):
                    mark_reviewed = True
                
                else:
                    IgM_lab = lab_report_table[lab_report_table["Test Results"].str.contains("IgM|IGM")]
                    IgM_lab = IgM_lab[IgM_lab["Test Results"].str.contains("HEPATITIS B|HBV|Hepatitis B")]
                
                    try:
                        IgM_lab["Date Collected"] = pd.to_datetime(IgM_lab["Date Collected"]).dt.date
                        IgM_lab = IgM_lab[IgM_lab["Date Collected"]>lab_date-relativedelta(months=6)]
                    except DateParseError:
                        IgM_lab["Date Received"] = pd.to_datetime(IgM_lab["Date Received"]).dt.date
                        IgM_lab = IgM_lab[IgM_lab["Date Received"]>lab_date-relativedelta(months=6)]
                        
                    Neg_IgM_lab = IgM_lab[IgM_lab["Test Results"].str.contains("Neg|NEG|See Below")]
                    Pos_IgM_lab = IgM_lab[IgM_lab["Test Results"].str.contains("Pos|POS|Det|DET|REA|Rea")]
                    
                    if acute_inv is None and chronic_inv is None:
                        #if len(resulted_test_table) == 1 and test_type == "Antibody" and resulted_test_table["Resulted Test"].str.contains('core IgG+IgM|IGG/IGM').any():#, regex=False,case = False
                        if len(resulted_test_table) == 1 and test_type == "Antibody" and resulted_test_table["Resulted Test"].str.contains(r"core.*igg.*igm",case =False,na= False).any():
                            mark_reviewed = True
                        elif len(resulted_test_table) == 1 and test_type == "Antibody" and "IgM" not in str(resulted_test_table["Resulted Test"]) and "IGM" not in str(resulted_test_table["Resulted Test"]): #add in logic for IgM
                            mark_reviewed = True
                        elif len(resulted_test_table) == 1 and test_type == "Antibody" and ("IgM" in str(resulted_test_table["Resulted Test"]) or "IGM" in str(resulted_test_table["Resulted Test"])) and "EQUIVOCAL" not in resulted_test_table["Coded Result / Organism Name"].iloc[0]:
                            #create_inv = True
                            #condition = "Hepatitis B, acute"
                            Hep_inv_assign = True
                            Hep_inv_assign_ids.append(event_id)
                            print("Hepatitis B, acute investigation to be assigned out")
                            what_do.append("Hepatitis B, acute investigation to be assigned out")
                            print(f"eventid = {event_id} and action = {what_do}")
                            hist[event_id].append("Hepatitis B, acute investigation to be assigned out")
                            NBS.go_to_home()
                            continue
                        elif len(resulted_test_table) == 1 and test_type == "Antibody" and "IgM" in str(resulted_test_table["Resulted Test"]).lower()  and "EQUIVOCAL" in resulted_test_table["Coded Result / Organism Name"].iloc[0] or "EQUIVOCAL" in resulted_test_table["Text Result"].iloc[0]:
                            mark_reviewed = True
                        elif test_type in ("Antigen", "DNA", "RNA"): 
                            #add in logic to check IgM and ALT results
                            if len(IgM_lab) == 0:
                                #create_inv = True
                                if alt_lab is not None:
                                    if alt_lab["num_res"].iloc[0] <= 200:            
                                        #condition = 'Hepatitis B virus infection, chronic'
                                        Hep_inv_assign = True
                                        Hep_inv_assign_ids.append(event_id)
                                        print("Hepatitis B, chronic investigation to be assigned out")
                                        what_do.append("Hepatitis B, chronic investigation to be assigned out")
                                        print(f"eventid = {event_id} and action = {what_do}")
                                        hist[event_id].append("Hepatitis B, chronic investigation to be assigned out")
                                        NBS.go_to_home()
                                        continue
                                    else:
                                        #condition = "Hepatitis B, acute"
                                        Hep_inv_assign = True
                                        Hep_inv_assign_ids.append(event_id)
                                        print("Hepatitis B, acute investigation to be assigned out")
                                        what_do.append("Hepatitis B, acute investigation to be assigned out")
                                        print(f"eventid = {event_id} and action = {what_do}")
                                        hist[event_id].append("Hepatitis B, acute investigation to be assigned out")
                                        NBS.go_to_home()
                                        continue
                                else:
                                    #condition = 'Hepatitis B virus infection, chronic'
                                    Hep_inv_assign = True
                                    Hep_inv_assign_ids.append(event_id)
                                    print("Hepatitis B, chronic investigation to be assigned out")
                                    what_do.append("Hepatitis B, chronic investigation to be assigned out")
                                    print(f"eventid = {event_id} and action = {what_do}")
                                    hist[event_id].append("Hepatitis B, chronic investigation to be assigned out")
                                    NBS.go_to_home()
                                    continue
                            elif len(Pos_IgM_lab) > 0:
                                #create_inv = True
                                #condition = "Hepatitis B, acute"
                                Hep_inv_assign = True
                                Hep_inv_assign_ids.append(event_id)
                                print("Hepatitis B, acute investigation to be assigned out")
                                what_do.append("Hepatitis B, acute investigation to be assigned out")
                                print(f"eventid = {event_id} and action = {what_do}")
                                hist[event_id].append("Hepatitis B, acute investigation to be assigned out")
                                NBS.go_to_home()
                                continue
                            elif len(Neg_IgM_lab) > 0:
                                #create_inv = True
                                #condition = "Hepatitis B virus infection, Chronic"
                                Hep_inv_assign = True
                                Hep_inv_assign_ids.append(event_id)
                                print("Hepatitis B, chronic investigation to be assigned out")
                                what_do.append("Hepatitis B, chronic investigation to be assigned out")
                                print(f"eventid = {event_id} and action = {what_do}")
                                hist[event_id].append("Hepatitis B, chronic investigation to be assigned out")
                                NBS.go_to_home()
                                continue
                    elif len(chronic_inv) > 0 and "Confirmed" in chronic_inv["Case Status"].values:
                            mark_reviewed = True
                    elif chronic_inv is not None and acute_inv is not None and test_type in ("Antigen", "DNA", "RNA"):
                        if len(chronic_inv) > 0 and "Confirmed" in chronic_inv["Case Status"].values:
                            mark_reviewed = True
                        elif len(chronic_inv) > 0 and "Probable" in chronic_inv["Case Status"].values and diff_days >= 183 and test_type == "Antigen":
                            update_status = True
                        elif len(chronic_inv) > 0 and "Probable" in chronic_inv["Case Status"].values and diff_days < 183 and test_type == "Antigen":
                            mark_reviewed = True
                        elif len(chronic_inv) > 0 and "Probable" in chronic_inv["Case Status"].values and test_type in ("DNA", "RNA"):
                            update_status = True

                        if len(acute_inv) > 0 and "Confirmed" in acute_inv["Case Status"].values and diff_days >= 183 and len(chronic_inv) == 0:
                            #create_inv = True
                            #condition = "Hepatitis B virus infection, Chronic"
                            Hep_inv_assign = True
                            Hep_inv_assign_ids.append(event_id)
                            print("Hepatitis B, chronic investigation to be assigned out")
                            what_do.append("Hepatitis B, chronic investigation to be assigned out")
                            print(f"eventid = {event_id} and action = {what_do}")
                            hist[event_id].append("Hepatitis B, chronic investigation to be assigned out")
                            NBS.go_to_home()
                            continue
                        elif len(acute_inv) > 0 and "Confirmed" in acute_inv["Case Status"].values and diff_days < 183:
                            associate = True
                        #elif len(acute_inv) > 0 and "Probable" in acute_inv["Case Status"].values and test_type == "DNA":
                            #change case status to confirmed
                            #update_status = True
                        elif len(acute_inv) > 0 and "Probable" in acute_inv["Case Status"].values and diff_days < 183:
                            #change case status to confirmed
                            update_status = True
                        elif len(acute_inv) > 0 and "Probable" in acute_inv["Case Status"].values and diff_days >= 183 and len(chronic_inv) == 0:
                            #create_inv = True
                            #condition = "Hepatitis B virus infection, Chronic"
                            Hep_inv_assign = True
                            Hep_inv_assign_ids.append(event_id)
                            print("Hepatitis B, chronic investigation to be assigned out")
                            what_do.append("Hepatitis B, chronic investigation to be assigned out")
                            print(f"eventid = {event_id} and action = {what_do}")
                            hist[event_id].append("Hepatitis B, chronic investigation to be assigned out")
                            NBS.go_to_home()
                            continue
                    elif acute_inv is not None and chronic_inv is not None and test_type in "Antibody":
                        if len(acute_inv) > 0:
                            mark_reviewed = True
                        elif "IgM" in str(resulted_test_table["Resulted Test"]) and diff_days < 183 and len(acute_inv) == 0 and "Probable" in chronic_inv["Case Status"].values:
                            #change to confirmed acute
                            update_inv_type = True
                            condition = "Hepatitis B, acute"
                        else:
                            mark_reviewed = True 
                
            ###ALT Logic###
            #Sometimes the numeric result will have a < or > in it which converts the type to a string so we have to deal with that
            elif test_condition == "Hepatitis" and test_type == "Alanine": 
                if resulted_test_table.empty: 
                    print("Could not parse") 
                    what_do.append("Could not parse result, skipped")
                    print(f"eventid = {event_id} and action = {what_do}")
                    hist[event_id].append("Could not parse result, skipped")
                    NBS.go_to_home()
                    continue
                else: 
                    # Extract Numeric Result (if available) 
                    numeric_result = None 
                    text_result = None 
                    if "Numeric Result" in resulted_test_table.columns and not resulted_test_table["Numeric Result"].isna().iloc[0]: 
                        try: 
                            numeric_result = int(resulted_test_table["Numeric Result"].iloc[0])
                        except ValueError:
                            match = re.search(r'\d+', str(resulted_test_table["Numeric Result"].iloc[0])) 
                            if match:
                                numeric_result = int(match.group()) 
                    if "Text Result" in resulted_test_table.columns and not resulted_test_table["Text Result"].isna().iloc[0]: 
                        try: 
                            text_result = int(resulted_test_table["Text Result"].iloc[0]) 
                        except ValueError: 
                            match = re.search(r'\d+', str(resulted_test_table["Text Result"].iloc[0])) 
                            if match: 
                                text_result = int(match.group())
                    # Determine the result value 
                    result_value = numeric_result if numeric_result is not None else text_result 
                    if result_value is not None:
                        if result_value > 200: 
                            if acute_inv is not None and chronic_inv is not None: 
                                if diff_days > 92: 
                                    mark_reviewed = True
                                elif diff_days <= 92: 
                                    if len(acute_inv) > 0:
                                        mark_reviewed = True 
                                    elif chronic_inv["Status"].iloc[0] == "Open":
                                        associate = True
                                        send_alt_email = True
                                        send_alt_email_ids.append(event_id)
                                        print("Send ALT Email for chronic open investigation")
                                        what_do.append("Send ALT Email for chronic open investigation")
                                    elif chronic_inv["Status"].iloc[0] == "Closed": 
                                        if "Hepatitis C" in chronic_inv["Condition"].iloc[0]:
                                            associate = True 
                                            condition = "Hepatitis C, acute"
                                            send_alt_email = True 
                                            send_alt_email_ids.append(event_id)
                                            print("Send ALT Email for investigation ")
                                            what_do.append("Send ALT Email for investigation ")
                                        elif "Hepatitis B" in chronic_inv["Condition"].iloc[0]: 
                                            send_alt_email = True 
                                            send_alt_email_ids.append(event_id)
                                            print("Send ALT Email for chronic investigation")
                                            what_do.append("Send ALT Email for chronic investigation")
                            elif chronic_inv is None and acute_inv is None: 
                                mark_reviewed = True 		
                        else: 
                            mark_reviewed = True 
                    else: 
                        print("Could not parse result")
                        what_do.append("Could not parse result, skipped")
                        print(f"eventid = {event_id} and action = {what_do}")
                        hist[event_id].append("Could not parse result, skipped")
                        NBS.go_to_home()
                        continue
        else:
            print("More than one test in ELR")
            what_do.append("Skip, more than one test in ELR")
            print(f"eventid = {event_id} and action = {what_do}")
            hist[event_id].append("Skip, more than one test in ELR")
            print(review_queue_table[review_queue_table["Local ID"] == event_id]["Patient"])
            NBS.go_to_home()
            continue
        ###If there is an open investigation, associate the lab to that investigation###
        if investigation_table is not None:
            open_inv = None
            open_inv = investigation_table[investigation_table["Condition"].str.contains(test_condition)]
            open_inv = open_inv[open_inv["Status"].str.contains("Open")]
            if len(open_inv) >= 1:
                associate = True
                mark_reviewed = False
                create_inv = False
                update_status = False
                update_inv_type = False
        #changed by vaishnavi on 9/29/2026 to check merges for negative rna labs as well.
        #Grab the first and last name of the patient. NBS names can be FIRST LAST, FIRST I LAST, or carry a suffix.
        #First token is the first name; last token is the last name, stepping back past a suffix (JR, SR, II...).
        #Match the full first and last name against the patient list so unrelated people who only share the first
        #couple of letters and a birth date are not falsely flagged as merges.
        potiental_merge = False
        name_tokens = pat_name.split()
        suffixes = {"JR", "SR", "II", "III", "IV", "V"}
        first_name = name_tokens[0]
        last_name = name_tokens[-1]
        if last_name.upper().strip(".,") in suffixes and len(name_tokens) >= 3:
            last_name = name_tokens[-2]
        first_name = first_name.upper().strip(",")
        last_name = last_name.upper().strip(",")
        dob_matches = NBS.patient_list.loc[NBS.patient_list.BIRTH_DT == pat_dob]
        patient_addresses = {
            address.strip().upper()
            for address in dob_matches.STREET_ADDRESS_1.fillna("").astype(str)
            if address.strip()
        }
        same_name = (
            (dob_matches.FIRST_NM == first_name)
            & (dob_matches.LAST_NM == last_name)
        )
        same_address = (
            dob_matches.STREET_ADDRESS_1.fillna("").astype(str).str.strip().str.upper().isin(patient_addresses)
            if patient_addresses
            else pd.Series(False, index=dob_matches.index)
        )
        matches = dob_matches.loc[same_name | same_address]
        unique_profiles = matches.PERSON_PARENT_UID.dropna().unique()
        if len(unique_profiles) >= 2:
            print('Possible merge(s) found. Lab skipped.')
            what_do.append('Possible merge(s) found. Lab skipped.')
            print(f"eventid = {event_id} and action = {what_do}")
            hist[event_id].append('Possible merge(s) found. Lab skipped.')
            potiental_merge = True
            merges.append(event_id)
            merge_ids.append(str(unique_profiles))
            NBS.go_to_home()
            continue
        #Now that we have determined what action we want to take, we need to actually do it
        if mark_reviewed == True and create_inv == False and update_status == False:
            
            for i in range(3):
                try:
                    timeout= NBS.wait_before_timeout + i*10
                    WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="doc3"]/form/div[2]/table/tbody/tr/td[1]/input'))) #//*[@id="doc3"]/form/div[2]/table/tbody/tr/td[1]/input
                    NBS.find_element(By.XPATH, '//*[@id="doc3"]/form/div[2]/table/tbody/tr/td[1]/input').click()
                    print("Mark as Reviewed")
                    what_do.append("Mark as Reviewed")
                    print(f"eventid = {event_id} and action = {what_do}")
                    hist[event_id].append("Mark as Reviewed")
                    break
                except TimeoutException:
                    print(f"Timeout waiting for mark_reviewed, retry_number: {i}")
                except StaleElementReferenceException:
                    print(f"StaleElementReferenceException for mark_reviewed, trying again... retry_number: {i}")
                except Exception as e:
                    print(f"exception: {e} occurred for mark_reviewed, trying again... retry_number: {i}")
        
        
        elif create_inv == True and update_status == False:
            #don't create an investigation for female patients that are 14-49 

            if test_condition == "Hepatitis C" and pat_gen == "Female" and  5113 <= age.days <= 18263:
                Female_handled_epi=True
                Female_handled_epi_ids.append(event_id)
                print("Female patient between 14-49, EOC assign out for investigation to Field Epi as Hepatitis C, chronic")
                what_do.append("Female patient between 14-49, EOC assign out for investigation to Field Epi as Hepatitis C, chronic")
                print(f"eventid = {event_id} and action = {what_do}")
                hist[event_id].append("Female patient between 14-49, EOC assign out for investigation to Field Epi as Hepatitis C, chronic")
                NBS.go_to_home()
                continue
                #Hep C acute investigations need to be followed up by a field epi
            if condition == "Hepatitis C, acute" and create_inv == False:
                Hep_inv_assign=True
                Hep_inv_assign_ids.append(event_id)
                print("Hepatitis C, acute investigation. Leave for field epi follow up.")
                what_do.append("Hepatitis C, acute investigation. Leave for field epi follow up.")
                print(f"eventid = {event_id} and action = {what_do}")
                hist[event_id].append("Hepatitis C, acute investigation. Leave for field epi follow up.")
                NBS.go_to_home()
                continue
            
            
        
            #check to make sure the address is from Maine
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="Address"]')))
            add_elem = NBS.find_element(By.XPATH, '//*[@id="Address"]')
            address = add_elem.text
            if 'ME' not in address:
                print('Out of State Patient Lab skipped.')
                what_do.append('Out of State Patient Lab skipped.')
                print(f"eventid = {event_id} and action = {what_do}")
                hist[event_id].append('Out of State Patient Lab skipped.')
                NBS.go_to_home()
                continue
            
            #create investigation
            create_investigation_button_path = '//*[@id="doc3"]/form/div[2]/table/tbody/tr/td[2]/input[1]'
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, create_investigation_button_path)))
            NBS.find_element(By.XPATH, create_investigation_button_path).click()
            select_condition_field_path = '//*[@id="ccd_ac_table"]/tbody/tr[1]/td/input'
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, select_condition_field_path)))
            NBS.find_element(By.XPATH, select_condition_field_path).send_keys(condition)
            submit_button_path = '/html/body/table/tbody/tr/td/table/tbody/tr[3]/td/table/thead/tr[2]/td/div/table/tbody/tr/td/table/tbody/tr/td[4]/table[1]/tbody/tr[1]/td/input'
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, submit_button_path)))
            NBS.find_element(By.XPATH, submit_button_path).click()
            NBS.read_address()
            for i in range(3):
                try:
                    NBS.set_state('M')
                    break
                except NoSuchElementException as e:
                    print(f"No state name found, retrying {i}")
                except Exception as e:
                    print(f"exception: {e} occurred for state M, trying again... retry_number: {i}")
            #NBS.set_country('UNITED S')
            for i in range(3):
                try:
                    NBS.set_country('UNITED S')
                    break
                except NoSuchElementException as e:
                    print(f"No country name found, retrying {i}")
                except Exception as e:
                    print(f"exception: {e} occurred for country UNITED S, trying again... retry_number: {i}")
            if not NBS.county and NBS.city:
                NBS.county = NBS.county_lookup(NBS.city, 'Maine')
                NBS.write_county()
            if not NBS.zip_code and NBS.street and NBS.city:
                NBS.zip_code = NBS.zip_code_lookup(NBS.street, NBS.city, 'ME')
                NBS.write_zip()
            NBS.check_ethnicity()
            NBS.check_race()
            NBS.patient_id = NBS.ReadPatientID()
            # commented by Vaishnavi - asked to ignore if any missing demographics will be handled in data cleaning 
            '''if not all([NBS.street, NBS.city, NBS.zip_code, NBS.county, NBS.ethnicity, NBS.unambiguous_race]):
                NBS.incomplete_address_log.append(NBS.ReadPatientID())
                body = f"A new investigation has been created for patient {NBS.ReadPatientID()}, but they are missing demographic information. The investigation has been left open for manual review."
                NBS.send_smtp_email("Chloe.Manchester@maine.gov", 'ERROR REPORT: NBSbot(Hepatitis ELR Review) AKA Audrey Hepbot', body, 'Hepatitis Investigation Missing Demographic Info email')'''
            
            NBS.GoToCaseInfo()
            investigation_status_down_arrow = '//*[@id="NBS_UI_19"]/tbody/tr[4]/td[2]/img'
               
            #set investigation status to closed by label instead of a fixed DOM index
            select_closed_investigation_status(NBS, investigation_status_down_arrow)
            NBS.set_state_case_id()
            NBS.set_county_and_state_report_dates(PH_report_date)
            #Reporting organization is automatically filled in
            
            #set reporting source type
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="NBS_UI_23"]/tbody/tr[1]/td[2]/img')))
            NBS.find_element(By.XPATH, '//*[@id="NBS_UI_23"]/tbody/tr[1]/td[2]/img').click()
            
            #Set reporting source to Laboratory
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="INV112"]/option[15]')))
            NBS.find_element(By.XPATH, '//*[@id="INV112"]/option[15]').click()
            #r
            #set case status
            case_status_path = '//*[@id="NBS_UI_2"]/tbody/tr[5]/td[2]/input' #//*[@id="NBS_UI_2"]/tbody/tr[5]/td[2]/img
            
            NBS.find_element(By.XPATH, case_status_path).send_keys(Keys.CONTROL+'a')
            if test_type != "Antibody":
                for i in range(3):
                    try:
                        timeout= NBS.wait_before_timeout + i*10
                        WebDriverWait(NBS,timeout).until(EC.presence_of_element_located((By.XPATH, case_status_path)))
                        NBS.find_element(By.XPATH, case_status_path).send_keys("Confirmed")
                        #set confirmation method to laboratory confirmed
                        WebDriverWait(NBS,timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="INV161"]/option[6]')))
                        NBS.find_element(By.XPATH, '//*[@id="INV161"]/option[6]').click()
                        break
                    except TimeoutException:
                        print(f"TimeoutException for case_status_path confirmed, trying again... retry_number: {i}")
                    except StaleElementReferenceException:
                        print(f"StaleElementReferenceException for case_status_path confirmed, trying again... retry_number: {i}")
                    except NoSuchElementException:
                        print(f"No case_status_path confirmed found, trying again... retry_number: {i}")
                        time.sleep(1)
                    except Exception as e:
                        print(f"{e} has occured for case_status_path confirmed, retry_number: {i}")
            elif test_type == "Antibody" or peri_inv == True:
                for i in range(3):
                    try:
                        timeout= NBS.wait_before_timeout + i*10
                        WebDriverWait(NBS,timeout).until(EC.presence_of_element_located((By.XPATH, case_status_path)))
                        NBS.find_element(By.XPATH, case_status_path).send_keys("Probable")
                        #set confirmation method to lab report
                        WebDriverWait(NBS,timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="INV161"]/option[7]')))
                        NBS.find_element(By.XPATH, '//*[@id="INV161"]/option[7]').click()
                        break
                    except TimeoutException:
                        print(f"TimeoutException for case_status_path Probable, trying again... retry_number: {i}")
                    except StaleElementReferenceException:
                        print(f"StaleElementReferenceException for case_status_path Probable, trying again... retry_number: {i}")
                    except NoSuchElementException:
                        print(f"No case_status_path Probable found, trying again... retry_number: {i}")
                        time.sleep(1)
                    except Exception as e:
                        print(f"{e} has occured for case_status_path Probable, retry_number: {i}")
            NBS.set_confirmation_date()
            
            NBS.write_general_comment(f'Created investigation from lab {event_id}. -nbsbot {NBS.now_str}')
            
            #add in lab info
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="tabs0head2"]')))
            NBS.find_element(By.XPATH, '//*[@id="tabs0head2"]').click()
            if test_type == "Antibody" or test_type == "Antigen":
                timeout = NBS.wait_before_timeout + i*10
                WebDriverWait(NBS,timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="LP38332_0_DT"]')))
                NBS.find_element(By.XPATH, '//*[@id="LP38332_0_DT"]').send_keys(lab_date.strftime('%m/%d/%Y'))
                WebDriverWait(NBS,timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[25]/td[2]/input')))
                NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[25]/td[2]/input').send_keys("Positive")
            elif test_type == "RNA":
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="LP38335_3_DT"]')))
                NBS.find_element(By.XPATH, '//*[@id="LP38335_3_DT"]').send_keys(lab_date.strftime('%m/%d/%Y'))
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[30]/td[2]/input')))
                NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[30]/td[2]/input').send_keys("Positive")
                if Genotype_test  is not None:
                    WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="ME121009"]')))
                    NBS.find_element(By.XPATH, '//*[@id="ME121009"]').send_keys(lab_date.strftime('%m/%d/%Y'))
                    WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[34]/td[2]/input')))
                    NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[34]/td[2]/input').send_keys("Yes")
                    if resulted_test_table["Coded Result / Organism Name"].iloc[0] != "":
                        print(f"fgen: {genotype}")
                        genotype = extract_genotype_result(resulted_test_table["Coded Result / Organism Name"])
                    elif resulted_test_table["Text Result"].iloc[0] != "":
                        print(f"sgen: {genotype}")
                        genotype = extract_genotype_result(resulted_test_table["Text Result"])
                    print(f"gen: {genotype}")
                    if genotype is not None:
                        NBS.find_element(By.XPATH, '//*[@id="ME121011"]').send_keys(genotype)
            elif test_type == "Genotype":
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="ME121009"]')))
                NBS.find_element(By.XPATH, '//*[@id="ME121009"]').send_keys(lab_date.strftime('%m/%d/%Y'))
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[34]/td[2]/input')))
                NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[34]/td[2]/input').send_keys("Yes")
                if resulted_test_table["Coded Result / Organism Name"].iloc[0] != "":
                    genotype = extract_genotype_result(resulted_test_table["Coded Result / Organism Name"])
                elif resulted_test_table["Text Result"].iloc[0] != "":
                    genotype = extract_genotype_result(resulted_test_table["Text Result"])
                elif resulted_test_table["Numeric Result"].iloc[0] != "":
                    numeric_result = resulted_test_table["Numeric Result"].iloc[0]
                    if isinstance(numeric_result, (int, float, np.integer, np.floating)):
                        genotype = int(numeric_result)
                    else:
                        numeric_result = str(numeric_result)
                        genotype_match = re.search(r'(\d+[A-Za-z])', numeric_result)
                        genotype = (
                            genotype_match.group(1)
                            if genotype_match
                            else re.search(r'(\d+)', numeric_result).group(1)
                        )
                if genotype is not None:
                    NBS.find_element(By.XPATH, '//*[@id="ME121011"]').send_keys(genotype)
                
            
            if alt_lab is not None:
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="1742_6"]')))
                NBS.find_element(By.XPATH, '//*[@id="1742_6"]').send_keys(re.findall(r'\b\d+\b',alt_lab["Test Results"].iloc[0])[0])
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV826"]')))
                #NBS.find_element(By.XPATH, '//*[@id="INV826"]').send_keys(re.findall(r'\b\d{2}/\d{2}/\d{4}\b',lab_report_table["Date Received"].iloc[0])[0])
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV826"]')))
                date_value = lab_report_table["Date Received"].iloc[0]
                if pd.isna(date_value):
                    for fallback in (alt_lab["Date Received"].iloc[0], alt_lab["Date Collected"].iloc[0]):
                        fallback = pd.to_datetime(fallback, errors='coerce')
                        if not pd.isna(fallback):
                            date_value = fallback
                            break
                if not pd.isna(date_value):
                    NBS.find_element(By.XPATH, '//*[@id="INV826"]').send_keys(date_value.strftime('%m/%d/%Y'))
                upper_limit = extract_reference_range_upper_limit(alt_lab["Test Results"].iloc[0])
                if upper_limit:
                    WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV827"]')))
                    NBS.find_element(By.XPATH, '//*[@id="INV827"]').send_keys(upper_limit)
                
            #WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="SubmitTop"]')))
            #NBS.find_element(By.XPATH, '//*[@id="SubmitTop"]').click()
            time.sleep(3)
            NBS.click_submit()
            for i in range(3):
                inv_text = NBS.ReadText('//*[@id="successMessages"]')
                if not inv_text or inv_text != "Investigation has been successfully saved in the system.":
                    print("Investigation not created, retrying...")
                    NBS.click_submit()
                else:
                    break
            try:
                NBS.check_jurisdiction()
            except NoSuchElementException:
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="SubmitTop"]')))
                NBS.find_element(By.XPATH, '//*[@id="SubmitTop"]').click()
                NBS.check_jurisdiction()
            if len(NBS.incomplete_address_log) > 0: 
                #NBS.click_submit()
                pass
            else:
                NBS.create_notification()  # debug this not sending notification for some reason
            #in covidlabreview, changed transfer_ownership_path to [4] instead of [3]
            print("Create Investigation: " + condition)
            what_do.append("Create Investigation: " + condition)
            print(f"eventid = {event_id} and action = {what_do}")
            hist[event_id].append("Create Investigation: " + condition)
        elif update_status == True and create_inv == False:
            #update investigation status
            #go to events 
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="doc3"]/form/div[1]/a')))
            NBS.find_element(By.XPATH,'//*[@id="doc3"]/form/div[1]/a').click()
            #click on investigation date
            #WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, f"//a[contains(text(),'{inv_date.strftime('%m/%d/%Y')}')]")))
            #NBS.find_element(By.XPATH,f"//a[contains(text(),'{inv_date.strftime('%m/%d/%Y')}')]").click()
            
            results = NBS.find_elements(By.XPATH,f"//a[contains(text(),'{inv_date.strftime('%m/%d/%Y')}')]")
            for result in results:
                try:
                    result.click()
                except  StaleElementReferenceException :
                    print ("StaleElementReferenceException, trying again...")
                except ElementNotInteractableException as e:
                    pass
            # click edit
            # click edit
            for i in range(3):
                try:
                    WebDriverWait(NBS, NBS.wait_before_timeout).until(
                        EC.element_to_be_clickable((By.XPATH, '//*[@id="delete"]'))
                    )
                    NBS.find_element(By.XPATH, '//*[@id="delete"]').click()
                    break
                except TimeoutException:
                    print(f"Timeout waiting for edit button, retry_number: {i}")
                except StaleElementReferenceException:
                    print(f"StaleElementReferenceException for edit button, trying again... retry_number: {i}")
                except Exception as e:
                    print(f"exception: {e} occurred for edit button, trying again... retry_number: {i}")
            time.sleep(2) 
            # if the confirmation alert appears, accept it right away
            try:
                WebDriverWait(NBS, 15).until(EC.alert_is_present())
                alert = NBS.switch_to.alert
                alert.accept()
            except (TimeoutException, NoAlertPresentException):
                pass

            # wait for the edit page to finish loading before continuing
            WebDriverWait(NBS, NBS.wait_before_timeout).until(lambda d: d.execute_script("return document.readyState") == "complete")
            time.sleep(2)

            # then continue to open the case info/edit page
            NBS.GoToCaseInfo()
            # #click edit 
            # WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="delete"]')))
            # NBS.find_element(By.XPATH, '//*[@id="delete"]').click()
            # #click okay
            # try:
            #     WebDriverWait(NBS, 10).until(EC.alert_is_present())
            #     NBS.switch_to.alert.accept()
            #     time.sleep(5)
            # except TimeoutException:
            #     pass
            # #click case info tab 
            # #WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="tabs0head1"]')))
            # #NBS.find_element(By.XPATH, '//*[@id="tabs0head1"]').click()
            # NBS.GoToCaseInfo()
            # time.sleep(1)
            
            #change confirmation method to laboratory confirmed
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="INV161"]/option[6]')))
            lab_conf = NBS.find_element(By.XPATH, '//*[@id="INV161"]/option[6]')
            if lab_conf.is_selected():
                pass
            else:
                lab_conf.click()
            
            #update confirmation date
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV162"]')))
            NBS.find_element(By.XPATH, '//*[@id="INV162"]').clear()
            NBS.find_element(By.XPATH, '//*[@id="INV162"]').send_keys(lab_date.strftime('%m/%d/%Y'))
            
            #Enter confirmed
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="NBS_UI_2"]/tbody/tr[5]/td[2]/img')))
            NBS.find_element(By.XPATH, '//*[@id="NBS_UI_2"]/tbody/tr[5]/td[2]/img').click()
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="INV163"]/option[2]')))
            if not_a_case:
                NBS.find_element(By.XPATH, '//*[@id="INV163"]/option[3]').click()
                NBS.write_general_comment(f'\nNegative Hepatitis C RNA test for a patient with a probable Hepatitis C investigation. Case classification is changed from probable to Not a Case. Lab Id: {event_id} -nbsbot {NBS.now_str}')
            else:
                NBS.find_element(By.XPATH, '//*[@id="INV163"]/option[2]').click()
            
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="bd"]/h1/table/tbody/tr[1]/td[1]/a')))
            inv_type_elem = NBS.find_element(By.XPATH, '//*[@id="bd"]/h1/table/tbody/tr[1]/td[1]/a')
            inv_type = inv_type_elem.text
            
            if test_condition == "Hepatitis B" and test_type in ("Antigen", "DNA", "RNA") and "acute" in inv_type and not_a_case == False:
                NBS.write_general_comment(f'\nNew HBsAg+, HBeAg+, HBV DNA+ within 6 months. Case classification is changed from probable to confirmed. Lab Id: {event_id} -nbsbot {NBS.now_str}')
            if test_condition == "Hepatitis B" and test_type in ("Antigen", "DNA", "RNA") and "Chronic" in inv_type and not_a_case == False:
                NBS.write_general_comment(f'\nNew HBsAg+, HBeAg+, HBV DNA+ 6 months or more apart. Case classification is changed from probable to confirmed. Lab Id: {event_id} -nbsbot {NBS.now_str}')
            if test_condition == "Hepatitis C" and test_type in ("Genotype", "RNA") and "acute" in inv_type and not_a_case == False:
                NBS.write_general_comment(f'\nNew hepatitis C NAAT within 1 year. Case classification is changed from probable to confirmed. Lab Id: {event_id} -nbsbot {NBS.now_str}')
            if test_condition == "Hepatitis C" and test_type in ("Genotype", "RNA") and "chronic" in inv_type and not_a_case == False:
                NBS.write_general_comment(f'\nNew hepatitis C NAAT. Case classification is changed from probable to confirmed. Lab Id: {event_id} -nbsbot {NBS.now_str}')
                
            #add in lab info
            #Do we want to overwrite if there is already a test? No
            NBS.find_element(By.XPATH, '//*[@id="tabs0head2"]').click()
            if test_type == "Antibody" :
                if test_condition == "Hepatitis B":
                    if any(x in str(resulted_test_table["Resulted Test"]) for x in ["surface", "Surface", "SURFACE"]): 
                        date_path = '//*[@id="ME117002"]'
                        text_path = '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[18]/td[2]/input'
                    elif any(x in str(resulted_test_table["Resulted Test"]) for x in ["e Ab", "e ab", "E Ab", "E ab", "e An", "e an", "E An", "E an"]): 
                        date_path = '//*[@id="ME121002"]'
                        text_path = '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[20]/td[2]/input'
                    elif any(x in str(resulted_test_table["Resulted Test"]) for x in ["IgM", "IGM", "igm"]): 
                        date_path = '//*[@id="LP38325_4_DT"]'
                        text_path = '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[12]/td[2]/input'
                    else:
                        date_path = '//*[@id="LP38323_9_DT"]'
                        text_path = '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[10]/td[2]/input'
                elif test_condition == "Hepatitis C":
                    date_path = '//*[@id="LP38332_0_DT"]'
                    text_path = '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[25]/td[2]/input'
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, date_path)))
                date_elem = NBS.find_element(By.XPATH, date_path)
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, text_path)))
                text_elem = NBS.find_element(By.XPATH, text_path)
                if date_elem.get_attribute("value") == '' and text_elem.get_attribute("value") == '':
                    NBS.find_element(By.XPATH, date_path).send_keys(lab_date.strftime('%m/%d/%Y'))
                    NBS.find_element(By.XPATH, text_path).send_keys("Positive")
            elif test_type == "Antigen":
                if any(x in str(resulted_test_table["Resulted Test"]) for x in ["surface", "Surface", "SURFACE"]): 
                    date_path = '//*[@id="LP38331_2_DT"]'
                    text_path = '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[8]/td[2]/input'
                elif any(x in str(resulted_test_table["Resulted Test"]) for x in ["e Ag", "e ag", "E Ag", "E ag", "e An", "e an", "E An", "E an"]): 
                    date_path = '//*[@id="LP38329_6_DT"]'
                    text_path = '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[16]/td[2]/input'
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, date_path)))
                date_elem = NBS.find_element(By.XPATH, date_path)
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, text_path)))
                text_elem = NBS.find_element(By.XPATH, text_path)
                if date_elem.get_attribute("value") == '' and text_elem.get_attribute("value") == '':
                    NBS.find_element(By.XPATH, date_path).send_keys(lab_date.strftime('%m/%d/%Y'))
                    NBS.find_element(By.XPATH, text_path).send_keys("Positive")
            elif test_type == "RNA":
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="LP38335_3_DT"]')))
                date_elem = NBS.find_element(By.XPATH, '//*[@id="LP38335_3_DT"]')
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[28]/td[2]/input')))
                text_elem = NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[28]/td[2]/input')
                if date_elem.get_attribute("value") == '' and text_elem.get_attribute("value") == '':
                    NBS.find_element(By.XPATH, '//*[@id="LP38335_3_DT"]').send_keys(lab_date.strftime('%m/%d/%Y'))
                    if not_a_case == False:
                        NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[28]/td[2]/input').send_keys("Positive")
                    elif not_a_case:
                        NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[28]/td[2]/input').send_keys("Negative")
            elif test_type == "DNA":
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="LP38320_5_DT"]')))
                date_elem = NBS.find_element(By.XPATH, '//*[@id="LP38320_5_DT"]')
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[14]/td[2]/input')))
                text_elem = NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[14]/td[2]/input')
                if date_elem.get_attribute("value") == '' and text_elem.get_attribute("value") == '':
                    NBS.find_element(By.XPATH, '//*[@id="LP38320_5_DT"]').send_keys(lab_date.strftime('%m/%d/%Y'))
                    NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[14]/td[2]/input').send_keys("Positive")
            elif test_type == "Genotype":
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="ME121009"]')))
                date_elem = NBS.find_element(By.XPATH, '//*[@id="ME121009"]')
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[30]/td[2]/input')))
                text_elem = NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[30]/td[2]/input')
                if date_elem.get_attribute("value") == '' and text_elem.get_attribute("value") == '':
                    NBS.find_element(By.XPATH, '//*[@id="ME121009"]').send_keys(lab_date.strftime('%m/%d/%Y'))
                    #WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[30]/td[2]/input')))
                    NBS.find_element(By.XPATH, '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[30]/td[2]/input').send_keys("Yes")
                    if resulted_test_table["Coded Result / Organism Name"].iloc[0] != "":
                        if pd.isna(resulted_test_table["Coded Result / Organism Name"].astype(str).str.extract(r'(\d+[A-Za-z])').loc[0,0]):
                            genotype = resulted_test_table["Coded Result / Organism Name"].astype(str).str.extract(r'(\d+)').loc[0,0]
                        elif not pd.isna(resulted_test_table["Coded Result / Organism Name"].astype(str).str.extract(r'(\d+[A-Za-z])').loc[0,0]):
                            genotype = resulted_test_table["Coded Result / Organism Name"].astype(str).str.extract(r'(\d+[A-Za-z])').loc[0,0]
                    elif resulted_test_table["Text Result"].iloc[0] != "":
                        if pd.isna(resulted_test_table["Text Result"].astype(str).str.extract(r'(\d+[A-Za-z])').loc[0,0]):
                            genotype = resulted_test_table["Text Result"].astype(str).str.extract(r'(\d+)').loc[0,0]
                        elif not pd.isna(resulted_test_table["Text Result"].astype(str).str.extract(r'(\d+[A-Za-z])').loc[0,0]):
                            genotype = resulted_test_table["Text Result"].astype(str).str.extract(r'(\d+[A-Za-z])').loc[0,0]
                    if genotype is not None:
                        NBS.find_element(By.XPATH, '//*[@id="ME121011"]').send_keys(genotype)
            '''if alt_lab is not None:
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="1742_6"]')))
                NBS.find_element(By.XPATH, '//*[@id="1742_6"]').send_keys(re.findall(r'\b\d+\b',alt_lab["Test Results"].iloc[0])[0])
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV826"]')))
                #NBS.find_element(By.XPATH, '//*[@id="INV826"]').send_keys(re.findall(r'\b\d{2}/\d{2}/\d{4}\b',lab_report_table["Date Received"].iloc[0])[0])
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV826"]')))
                date_value = lab_report_table["Date Received"].iloc[0]
                date_str = date_value.strftime('%m/%d/%Y')
                NBS.find_element(By.XPATH, '//*[@id="INV826"]').send_keys(date_str)
                try:
                    ref_range = re.findall(r'(\d+-\d+)',alt_lab["Test Results"].iloc[0])
                    upper_limit_text = ref_range[0]
                except IndexError:
                    ref_range = re.findall(r'(\d+ - \d+)',alt_lab["Test Results"].iloc[0])
                    upper_limit_text = ref_range[0]
                upper_limit = upper_limit_text.rsplit('-',1)[-1]
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV827"]')))
                NBS.find_element(By.XPATH, '//*[@id="INV827"]').send_keys(upper_limit)'''
            if alt_lab is not None:
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="1742_6"]')))
                text_elem = NBS.find_element(By.XPATH, '//*[@id="1742_6"]')
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV826"]')))
                date_elem = NBS.find_element(By.XPATH, '//*[@id="INV826"]')
                if date_elem.get_attribute("value") == '' and text_elem.get_attribute("value") == '':
                    NBS.find_element(By.XPATH, '//*[@id="1742_6"]').send_keys(re.findall(r'\b\d+\b',alt_lab["Test Results"].iloc[0])[0])
                    received_dt = pd.to_datetime(lab_report_table["Date Received"].iloc[0], errors='coerce')
                    if not pd.isna(received_dt):
                        NBS.find_element(By.XPATH, '//*[@id="INV826"]').send_keys(received_dt.strftime('%m/%d/%Y'))
                    upper_limit = extract_reference_range_upper_limit(alt_lab["Test Results"].iloc[0])
                    if upper_limit:
                        WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV827"]')))
                        NBS.find_element(By.XPATH, '//*[@id="INV827"]').send_keys(upper_limit)
            #click on submit
            for i in range(3):
                try:
                    timeout = NBS.wait_before_timeout + i*10
                    WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="SubmitBottom"]')))
                    NBS.find_element(By.XPATH, '//*[@id="SubmitBottom"]').click()
                    associate = True
                    print("Update Status")
                    break
                except TimeoutException:
                    print(f"TimeoutException for submit_button for update status, trying again... retry_number: {i}")
                except StaleElementReferenceException:
                    print(f"StaleElementReferenceException for submit_button for update status, trying again... retry_number: {i}")
                except NoSuchElementException:
                    print(f"No submit_button for update status found, trying again... retry_number: {i}")
                    time.sleep(1)
                except Exception as e:
                    print(f"{e} has occured for submit_button for update status, retry_number: {i}")

            
            #go back to patient page
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="bd"]/div[1]/a')))
            NBS.find_element(By.XPATH, '//*[@id="bd"]/div[1]/a').click()
            
            #go to lab
            lab_link_path = f"//td[contains(text(),'{event_id.split()[0]}')]/../td/a"

            def find_clickable_lab_link(driver):
                return next(
                    (
                        element
                        for element in driver.find_elements(By.XPATH, lab_link_path)
                        if element.is_displayed() and element.is_enabled()
                    ),
                    False,
                )

            try:
                anc = WebDriverWait(NBS, NBS.wait_before_timeout).until(find_clickable_lab_link)
                anc.click()
            except (ElementNotInteractableException, NoSuchElementException, TimeoutException, StaleElementReferenceException):
                try:
                    WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="tabs0head0"]')))
                    NBS.find_element(By.XPATH, '//*[@id="tabs0head0"]').click()
                    anc = WebDriverWait(NBS, NBS.wait_before_timeout).until(find_clickable_lab_link)
                    anc.click()
                except (NoSuchElementException, TimeoutException, ElementNotInteractableException):
                    print(f"[audrey] WARNING: Could not find case {event_id.split()[0]} in audit table, skipping...")
                    continue
                
        #update investigation to acute if ALT > 200 and there is a closed chronic Hep C investigation, update if there is a Hep acute and there is a negative RNA test
        elif update_inv_type == True:
            #change condition status to acute
            #go to events 
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="doc3"]/div[1]/a')))
            NBS.find_element(By.XPATH,'//*[@id="doc3"]/div[1]/a').click()
            #click into investigation
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, f"//a[contains(text(),'{inv_date.strftime('%m/%d/%Y')}')]")))
            NBS.find_element(By.XPATH,f"//a[contains(text(),'{inv_date.strftime('%m/%d/%Y')}')]").click()
            #click change condition
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="changeCond"]')))
            NBS.find_element(By.XPATH, '//*[@id="changeCond"]').click()
            #navigate to the new window
            original_window = NBS.window_handles[0] #possible index error
            new_window = NBS.window_handles[1] #possible index error
            NBS.switch_to.window(new_window)
            #Enter either Hepatitis B/C, acute
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="subsect_chng_cond"]/tbody/tr[2]/td[2]/input')))
            NBS.find_element(By.XPATH, '//*[@id="subsect_chng_cond"]/tbody/tr[2]/td[2]/input').send_keys(condition)
            #click submit
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="popupButtonBottom"]/input[1]')))
            NBS.find_element(By.XPATH, '//*[@id="popupButtonBottom"]/input[1]').click()
            #click okay
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="confirmationText"]/tbody/tr[11]/td/input[1]')))
            NBS.find_element(By.XPATH, '//*[@id="confirmationText"]/tbody/tr[11]/td/input[1]').click()
            #go back to original window
            NBS.switch_to.window(original_window)
            #leave comment
            if condition == "Hepatitis B, acute":
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="DEM196"]')))
                NBS.find_element(By.XPATH, '//*[@id="DEM196"]').send_keys(f'\nNew IgM anti-HBc+ within 6 months. Case classification is changed from probable chronic to confirmed acute. -nbsbot Lab Id: {event_id} -nbsbot {NBS.now_str}')
                #NBS.write_general_comment(f'\nNew IgM anti-HBc+ within 6 months. Case classification is changed from probable chronic to confirmed acute. -nbsbot Lab Id: {lab_report_table["Event ID"].iloc[0]} -nbsbot {NBS.now_str}')
                '//*[@id="DEM196"]'
            elif condition == "Hepatitis C, acute":
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="DEM196"]')))
                NBS.find_element(By.XPATH, '//*[@id="DEM196"]').send_keys(f'\nNew ALT lab >200 within 3 months. Case classification is changed from chronic to confirmed acute. -nbsbot Lab Id: {event_id} -nbsbot {NBS.now_str}')
                
            #set investigation status to closed by label instead of a fixed DOM index
            investigation_status_down_arrow = '//*[@id="NBS_UI_19"]/tbody/tr[4]/td[2]/img'
            select_closed_investigation_status(NBS, investigation_status_down_arrow)
            #set case status to confirmed
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, case_status_path)))
            NBS.find_element(By.XPATH, case_status_path).send_keys("Confirmed")
            
            #go to hepatitis core tab
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="tabs0head2"]')))
            NBS.find_element(By.XPATH, '//*[@id="tabs0head2"]').click()
            
            #fill in lab info
            if test_type == "Antigen":
                if any(x in str(resulted_test_table["Resulted Test"]) for x in ["surface", "Surface", "SURFACE"]): 
                    date_path = '//*[@id="LP38331_2_DT"]'
                    text_path = '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[8]/td[2]/input'
                elif any(x in str(resulted_test_table["Resulted Test"]) for x in ["e Ag", "e ag", "E Ag", "E ag", "e An", "e an", "E An", "E an"]): 
                    date_path = '//*[@id="LP38329_6_DT"]'
                    text_path = '//*[@id="NBS_INV_HEP_UI_8"]/tbody/tr[16]/td[2]/input'
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, date_path)))
                date_elem = NBS.find_element(By.XPATH, date_path)
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, text_path)))
                text_elem = NBS.find_element(By.XPATH, text_path)
                if date_elem.get_attribute("value") == '' and text_elem.get_attribute("value") == '':
                    NBS.find_element(By.XPATH, date_path).send_keys(lab_date.strftime('%m/%d/%Y'))
                    NBS.find_element(By.XPATH, text_path).send_keys("Positive")
            elif test_type == "Alanine":
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="1742_6"]')))
                text_elem = NBS.find_element(By.XPATH, '//*[@id="1742_6"]')
                WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV826"]')))
                date_elem = NBS.find_element(By.XPATH, '//*[@id="INV826"]')
                if date_elem.get_attribute("value") == '' and text_elem.get_attribute("value") == '':
                    if resulted_test_table["Numeric Result"].iloc[0] != "": #possible index error
                        NBS.find_element(By.XPATH, '//*[@id="1742_6"]').send_keys(resulted_test_table["Numeric Result"].iloc[0])  #possible index error
                    elif resulted_test_table["Text Result"].iloc[0] != "":  #possible index error  
                        NBS.find_element(By.XPATH, '//*[@id="1742_6"]').send_keys(resulted_test_table["Text Result"].iloc[0]) #possible index error
                    NBS.find_element(By.XPATH, '//*[@id="INV826"]').send_keys(lab_date.strftime('%m/%d/%Y'))
                    
                    WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.presence_of_element_located((By.XPATH, '//*[@id="INV827"]')))
                    NBS.find_element(By.XPATH, '//*[@id="INV827"]').send_keys(resulted_test_table["Ref Range To"].iloc[0]) #possible index error
                    
            #click submit
            for i in range(3):
                try:
                    timeout = NBS.wait_before_timeout + i*10
                    WebDriverWait(NBS, timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="SubmitTop"]')))
                    NBS.find_element(By.XPATH, '//*[@id="SubmitTop"]').click()
                    print("Update investigation to acute")
                    what_do.append("Update investigation to acute")
                    print(f"eventid = {event_id} and action = {what_do}")
                    hist[event_id].append("Update investigation to acute")
                    break
                except StaleElementReferenceException:
                    print(f"StaleElementReferenceException for click submit for Update investigation to acute , trying again... retry_number: {i}")
                except TimeoutException:
                    print(f"TimeoutException for click submit Update investigation to acute, trying again... retry_number: {i}")
                except NoSuchElementException:
                    print(f"No submit Update investigation to acute, trying again... retry_number: {i}")
                    time.sleep(1)
                except Exception as e:
                    print(f"{e} has occured for submit Update investigation to acute, retry_number: {i}")
        #associate with investigation
        #click on associate button
        if associate == True:
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="doc3"]/form/div[2]/table/tbody/tr/td[2]/input[2]')))
            NBS.find_element(By.XPATH, '//*[@id="doc3"]/form/div[2]/table/tbody/tr/td[2]/input[2]').click()
            time.sleep(3)
            #identify investigation, name and date? maybe index from investigations table
            inv_to_assoc = investigation_table[investigation_table["Condition"].str.contains(test_condition)]
            inv_to_assoc = inv_to_assoc.reset_index(drop=True)
            for row_position in range(len(inv_to_assoc)):
                inv_ind = row_position + 1
                xpath = f"//*[@id='parent']/tbody/tr[{inv_ind}]/td[1]/div/input"
                WebDriverWait(NBS, NBS.wait_before_timeout).until(
                    EC.element_to_be_clickable((By.XPATH, xpath))
                )
                NBS.find_element(By.XPATH, xpath).click()
            #click submit
            WebDriverWait(NBS,NBS.wait_before_timeout).until(EC.element_to_be_clickable((By.XPATH, '//*[@id="Submit"]')))
            NBS.find_element(By.XPATH, '//*[@id="Submit"]').click()
            print("Associate with Investigation")
            if update_status == True:
                what_do.append("Update and Associate with Investigation")
                print(f"eventid = {event_id} and action = {what_do}")
                hist[event_id].append("Update and Associate with Investigation")
            else:
                what_do.append("Associate with Investigation")
                print(f"eventid = {event_id} and action = {what_do}")
                hist[event_id].append("Associate with Investigation")
        '''if send_alt_email == True:
            body = f"An Alanine Aminotransferase ELR needs to be manually reviewed. The lab ID is {event_id}"
            NBS.send_smtp_email("Chloe.Manchester@maine.gov", 'ERROR REPORT: NBSbot(Hepatitis ELR Review) AKA Audrey Hepbot', body, 'Hepatitis Manual Review email')
            if len(what_do) == 0:
                what_do.append("Send ALT Email")
                print(f"eventid = {event_id} and action = {what_do}")
                hist[event_id].append("Send ALT Email")
            
        elif send_inv_email == True:
            body = f"A patient has multiple Hepatitis investigations of the same condition with a probable/confirmed status. {existing_investigations}"
            NBS.send_smtp_email("Chloe.Manchester@maine.gov", 'ERROR REPORT: NBSbot(Hepatitis ELR Review) AKA Audrey Hepbot', body, 'Hepatitis Investigation Review email')
            if len(what_do) == 0:
                what_do.append("Send Multiple Investigation Email")
                print(f"eventid = {event_id} and action = {what_do}")
                hist[event_id].append("Send Multiple Investigation Email")'''
        
        if send_peri_email == True:
            body = f"perivous perinatal hepatitis c with new positive lab result {event_id}"
            NBS.send_smtp_email(f"Helen.Price-Wharff@maine.gov", 'REPORT: NBSbot(Hepatitis ELR Review) AKA Audrey Hepbot', body, 'perinatal investiagtion')
            if len(what_do) == 0:
                what_do.append("Send Multiple Investigation Email")
                print(f"eventid = {event_id} and action = {what_do}")
                hist[event_id].append("Send Multiple Investigation Email")

        NBS.go_to_home()
        time.sleep(3)

    completion_message = (
    f"Audrey has finished running on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}. "
    f"Total labs reviewed: {len(reviewed_ids)}."
)
    NBS.send_smtp_email("disease.reporting@maine.gov", "Audrey Completed", completion_message, "Daily Bot Run Notification")
    print("sent daily bot run notification")

    #add in email for no start date investigations seperate email (By vaishnavi)
    '''if no_start_date:
        body = f"There were investigations with no start date found during the run.{no_start_date_ids}"
        NBS.send_smtp_email("disease.reporting@maine.gov", "Audrey  No Start Date", body)'''

    '''if len(merges) >= 1:
            # Patient Ids: {merge_ids}
        body = f"Potential merges have been identified for patients associated with the following ELRs: {merges}."
        NBS.send_smtp_email("disease.reporting@maine.gov", 'Merge Report: NBSbot(Hepatitis ELR Review) AKA Audrey Hepbot', body, 'Hepatitis Merge Review email')'''

    if merge_ids or Hep_inv_assign_ids or Female_handled_epi_ids or no_start_date_ids or perinatal_inv_ids or caseless_assign_ids or below_36_months_ids or no_collection_date_ids or send_inv_email_ids or send_alt_email_ids:
        email_body = ""
    
        if len(merges) >= 1:
            # Patient Ids: {merge_ids}
            print("potiental merges ids:", merges)
            body = f"Potential merges have been identified for patients associated with the following ELRs: {merges}."
        
        if no_start_date_ids:
            print("no investiagtion start date Hepatitis investigation ids:",no_start_date_ids)
            body = f"There were investigations with no start date found during the run.{no_start_date_ids}"

        if Hep_inv_assign_ids:
            print("collected Hepatitis investigation ids:",Hep_inv_assign_ids)
            email_body += f"Hepatitis investigation to be assigned out. The lab ID is {Hep_inv_assign_ids}\n\n"
                
        if Female_handled_epi_ids :
            print("collected female handled epi ids:",Female_handled_epi_ids)
            email_body += f"Female patient between 14-49, EOC assign out for investigation to Field Epi as Hepatitis C, chronic. The lab ID is {Female_handled_epi_ids}\n\n"
        
        if caseless_assign_ids:
            print("collected caseless assign ids:",caseless_assign_ids)
            email_body += f"Patient result has < in the result, leave for an epi. The lab ID is {caseless_assign_ids}\n\n"   
            
        if perinatal_inv_ids:
            print("collected perinatal investigation ids:",perinatal_inv_ids)
            email_body += f"Patient has a perinatal investigation, leave for an epi. The lab ID is {perinatal_inv_ids}\n\n"

        if below_36_months_ids:
            print("collected patient below 36 months ids:",below_36_months_ids)
            email_body += f"Patient is less than 36 months old. Check the lab result to determine if assignment of a perinatal case and/or perinatal referral is appropriate.The lab ID is {below_36_months_ids}\n\n"
        
        if no_collection_date_ids:
            print("collected no collection date in lab reports ids:",no_collection_date_ids)
            email_body += f"Lab has no collection date, requires EOC review . The lab ID is {no_collection_date_ids}\n\n"
        
        if send_alt_email_ids :
            print("collected send alt email ids:",send_alt_email_ids)
            email_body += f"An Alanine Aminotransferase ELR needs to be manually reviewed. The lab ID is {send_alt_email_ids}\n\n"

        if send_inv_email_ids:
            print("collected send inv email ids:",send_inv_email_ids)
            email_body += f"A patient has multiple Hepatitis investigations of the same condition with a probable/confirmed status. The lab ID is {send_inv_email_ids}\n\n"
        
        
        if email_body:
            NBS.send_smtp_email("disease.reporting@maine.gov", 'ERROR REPORT: NBSbot(Hepatitis ELR Review) AKA Audrey Hepbot', email_body, 'Hepatitis Manual Review email')
   
    print(len(reviewed_ids))
    print(len(what_do))
    #print(hist)
    import json
    #what_do_new = []
    for key, value in hist.items():
        #what_do_new.append(json.dumps(value) if value else "")
        if len(value) > 1:
            print(f"{key}: {value}")
    
    
    bot_act = activity_dataframe()
    NBS.safe_save_excel(bot_act, f"Hepatitis_bot_activity_{datetime.now().date().strftime('%m_%d_%Y')}.xlsx")
    print("Excel file created")


def get_test_condition(resulted_test_table, test_type):
    if any(x in str(resulted_test_table["Resulted Test"].values[0]) for x in ["Hepatitis C", "HEPATITIS C", "HCV", "Hep C"]):         
        test_condition = "Hepatitis C"
    elif any(x in str(resulted_test_table["Resulted Test"].values[0]) for x in ["Hepatitis B", "HEPATITIS B", "HBV"]):         
        test_condition = "Hepatitis B"
    elif any(x in str(resulted_test_table["Resulted Test"].values[0]) for x in ["Alanine", "ALT"]): 
        test_condition = "Hepatitis"
    else:
        test_condition = "Hepatitis A"
    # Check if the test is antibody, antigen, RNA, DNA or genotype
    if any(x in str(resulted_test_table["Resulted Test"].values[0]) for x in ["Ab", "AB", "IgG", "IgM", "ANTIBODY", "Antibody", "antibody", "IGG", "IgG"]):         
        test_type = "Antibody"
    elif any(x in str(resulted_test_table["Resulted Test"].values[0]) for x in [" Ag", " AG", "Antigen", "antigen", "ANTIGEN"]):         
        test_type = "Antigen"
    elif any(x in str(resulted_test_table["Resulted Test"].values[0]) for x in ["RNA", "Qnt", "Quant"]):         
        test_type = "RNA"
    elif "DNA" in str(resulted_test_table["Resulted Test"].values[0]):         
        test_type = "DNA" 
    elif any(x in str(resulted_test_table["Resulted Test"].values[0]) for x in ["Gen", "gen", "GEN"]):         
        test_type = "Genotype"
    elif any(x in str(resulted_test_table["Resulted Test"].values[0]) for x in ["Alanine", "ALT"]): 
        test_type = "Alanine"
        
    return test_condition, test_type
            
if __name__ == '__main__':
    print("Run bots via start_bots.py (shared Chrome session); direct execution is no longer supported.")
