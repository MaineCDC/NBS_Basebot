# -*- coding: utf-8 -*-
"""
Created on Wed Apr 17 10:35:46 2024

@author: Jared.Strauch
"""
from tqdm import tqdm
import time
import traceback
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import NoSuchElementException
from selenium.common.exceptions import ElementNotInteractableException
from selenium.common.exceptions import StaleElementReferenceException
from selenium.common.exceptions import TimeoutException
import pandas as pd
from datetime import datetime
import smtplib, ssl
from email.message import EmailMessage
from threading import Event
import re

from dotenv import load_dotenv
import os
from decorator import error_handle

def generator():
    while True:
        yield

reviewed_ids = []
what_do = []
reason = []

is_in_production = os.getenv('ENVIRONMENT', 'production') != 'development'

# ['CAS11048177ME01', 'CAS11048461ME01'] ['acute, not convalescent. Confirmation method is missing', 'acute, not convalescent.']
@error_handle
def start_giardia(username, password, login_complete: Event=None, is_logged_in=False):
    
    from .giardia import Giardia
    

    load_dotenv()
    dry_run = os.getenv("DRY_RUN", "").strip().lower() in ("1", "true", "yes")
    if dry_run:
        print("[Giardia] DRY-RUN enabled: no approvals, rejections, or emails will be sent.")
    
    # Environment is driven by .env (ENVIRONMENT=development -> test site).
    # Computed here, after load_dotenv(), so it reflects .env rather than only a
    # shell variable. Defaults to production when ENVIRONMENT is unset.
    is_in_production = os.getenv('ENVIRONMENT', 'production') != 'development'
    from bot_env import is_production, target_site_label
    print(f"[giardia] target site: {target_site_label('giardia')}")
    NBS = Giardia(production=is_production('giardia'))
    print(f"[giardia] Giardia object created")
    NBS.set_credentials(username, password)
    print(f"[giardia] Credentials set")
    print(f"[giardia] About to login (is_logged_in={is_logged_in})...")
    NBS.log_in(is_logged_in)
    print(f"[giardia] Login complete, setting event...")
    if login_complete:
        login_complete.set()
    print(f"[giardia] Login event set. Now navigating to approval queue...")
    # NBS.log_in_v2()
    NBS.GoToApprovalQueue()
    print(f"[giardia] Successfully navigated to approval queue!")

    patients_to_skip = set()
    error_list = []
    error = False
    n = 1
    gone_home = -1
    attempt_counter = 0

    
    with open("patients_to_skip.txt", "r") as patient_reader:
        patients_to_skip |= set(patient_reader.readlines())

    # Sort queue first to get only Giardia cases
    paths = {
        "clear_filter_path":'//*[@id="removeFilters"]/a/font',
        "description_path":'/html/body/div[2]/form/div/table[2]/tbody/tr/td/table/thead/tr/th[8]/img',
        "clear_checkbox_path":'/html/body/div[2]/form/div/table[2]/tbody/tr/td/table/thead/tr/th[8]/div/label[2]/input',
        "click_ok_path":'/html/body/div[2]/form/div/table[2]/tbody/tr/td/table/thead/tr/th[8]/div/label[1]/input[1]',
        "click_cancel_path":'/html/body/div[2]/form/div/table[2]/tbody/tr/td/table/thead/tr/th[8]/div/label[1]/input[2]',
        "tests":["Giardiasis"],
        "submit_date_path":'/html/body/div[2]/form/div/table[2]/tbody/tr/td/table/thead/tr/th[3]/a'
    }
    
    print("Sorting queue to filter for Giardia cases...")
    NBS.SortQueue(paths)
    
    # Count the number of Giardia cases in the queue
    print("Counting Giardia cases in queue...")
    giardia_case_count = NBS.disease_case_count("Giardia", 20)
    
    # Check if there are any cases to process
    if giardia_case_count == 0:
        print("No Giardia cases found in queue. Exiting.")
        with open("patients_to_skip.txt", "w") as patient_writer:
            patient_writer.write("\n".join(patients_to_skip) + "\n")
        return
    
    # These result lists are module-level; clear them so a fresh round-robin
    # pass doesn't re-save the previous pass's cases.
    reviewed_ids.clear(); what_do.clear(); reason.clear()
    save_every = int(os.getenv("SAVE_EVERY_CASES", "10"))

    # Whole queue per pass: limit is the live case count from the queue.
    limit = giardia_case_count

    print(f"Set limit to {limit}")

    page = 2
    loop = tqdm(generator())
    for _ in loop:
        print(f"current limit: {limit}", "starting_iteration:", loop.n)

        #check if the bot has gone through the set limit of reviews
        if loop.n >= limit:
            break

        # Incremental save: snapshot every save_every iterations so a hard kill
        # loses at most that batch, not the whole pass. (Append+dedup by Inv ID.)
        if loop.n and loop.n % save_every == 0 and len(reviewed_ids) > 0:
            NBS.save_and_print_results("giardia",
                {'Inv ID': reviewed_ids, 'Action': what_do, 'Reason': reason}, "final")

        try:
            #Sort review queue so that only giardia investigations are listed
            NBS.SortQueue(paths)
            print(f"sorting queue...: {NBS.queue_loaded}", "current_iteration:", loop.n)

            if NBS.queue_loaded == False:
                NBS.queue_loaded = None
                if gone_home > NBS.num_attempts and loop.n >= limit:
                    print("No case in approval queue, ending...")
                    break
                print("failed to go to home, skipping to approval queue...")
                gone_home += 1
                continue
            elif NBS.queue_loaded:
                NBS.queue_loaded = None
                print("failed to go to home, approval queue didn't load, breaking....")
                break
            
            NBS.CheckFirstCase(n)
            print("checked first case", "current_iteration:", loop.n)
            
            if NBS.condition == 'Giardiasis':
                NBS.GoToNCaseInApprovalQueue(n)
                print(f"navigated to first case in queue - {n}", "current_iteration:", loop.n)
                if NBS.queue_loaded == False:
                    NBS.queue_loaded = None
                    if gone_home > NBS.num_attempts and loop.n >= limit:
                        print("No case in approval queue, ending...")
                        break
                    print("failed to go to home, skipping to approval queue...")
                    gone_home += 1
                    continue

                inv_id = NBS.find_element(By.XPATH,'//*[@id="bd"]/table[3]/tbody/tr[2]/td[1]/span[2]').text 
                print(f"present, {inv_id}-{n}", "current_iteration:", loop.n)
                
                if inv_id in patients_to_skip:
                    print(f"skipping, {inv_id}", "current_iteration:", loop.n)
                    NBS.ReturnApprovalQueue()
                    print("going to approval queue", "current_iteration:", loop.n)
                    n += 1
                    print("Making up for skipped case with increased limit...", "current_iteration:", loop.n)
                    continue
                
                NBS.StandardChecks()
                print(f"[Giardia] inv_id={inv_id} issues={NBS.issues}")

                print("finished running standard checks", "current_iteration:", loop.n)
                actioned = False
                NBS.ReturnApprovalQueue()
                if not NBS.issues:
                    reviewed_ids.append(inv_id)
                    what_do.append("Approve Notification")
                    reason.append("Approved")
                    print("approved", "current_iteration:", loop.n)
                    if not dry_run:

                        NBS.ApproveNotification()
                        actioned = True
                        print(f"Approved notification for {inv_id}")
                    else:
                        print(f"[DRY-RUN] would APPROVE {inv_id} (no issues)")
                                        
                    # NBS.SendGiardiaEmail("Hey, please don't change anything at all and just click CN", inv_id)
                    # NBS.ReturnApprovalQueue()
                    # print("returning to approval queue..", "current_iteration:", loop.n)

                #NBS.ReturnApprovalQueue()
                print("returning to approval queue..", "ending_iteration:", loop.n)

                if NBS.queue_loaded:
                    NBS.queue_loaded = None
                    if gone_home > NBS.num_attempts and loop.n >= limit:
                        print("No case in approval queue, ending...")
                        break
                    print("failed to go to home, skipping to approval queue...")
                    gone_home += 1
                    continue

                if len(NBS.issues) > 0:
                    NBS.SortQueue(paths)
                    print("sorting queue to correlate issues...", "current_iteration:", loop.n)

                    if NBS.queue_loaded == False:
                        NBS.queue_loaded = None
                        print("failed to go to home, skipping to approval queue....", "current_iteration:", loop.n)
                        continue

                    NBS.CheckFirstCase(n)
                    print(f"check for matching first case - {n}", "current_iteration:", loop.n)

                    NBS.final_name = NBS.patient_name
                    
                    if NBS.final_name == NBS.initial_name:
                        # Reject by the verified row. If the rejection itself fails,
                        # advance past the case rather than spin on it forever.
                        try:
                            NBS.RejectNotification(n)
                        except Exception as reject_error:
                            print(f"RejectNotification failed for {inv_id}: {reject_error}", "current_iteration:", loop.n)
                            NBS.num_fail += 1
                            n += 1
                            NBS.GoToApprovalQueue()
                            continue

                        reviewed_ids.append(inv_id)
                        what_do.append("Reject Notification")
                        reason.append(' '.join(NBS.issues))
                        print("rejected", "current_iteration:", loop.n)

                        body = ''
                        if  all(case in NBS.issues  for case in ['City is blank.', 'County is blank.', 'Zip code is blank.']):
                            body = 'Hey, please only update City, Zip Code and County, then Click CN'
                        elif NBS.CorrectCaseStatus:
                            body = f'Hey, please only update the case status to {NBS.CorrectCaseStatus}, then click CN for this case.'
                        if body:
                            print('mail', body, "current_iteration:", loop.n)
                            NBS.SendGiardiaEmail(body, inv_id)

                        NBS.GoToApprovalQueue()
                        print(f"returning approval queue....: {NBS.queue_loaded}", "current_iteration:", loop.n)
                    elif NBS.final_name != NBS.initial_name:
                        print(f"here : {NBS.final_name} {NBS.initial_name}", "current_iteration:", loop.n)
                        print('Case at top of queue changed. No action was taken on the reviewed case.', "current_iteration:", loop.n)
                        NBS.num_fail += 1
                        # Advance past the un-actioned case so a stuck case can't
                        # block every case behind it (mirrors the anaplasma fix).
                        n += 1
                        NBS.GoToApprovalQueue()
            else:
                if attempt_counter < NBS.num_attempts:
                    attempt_counter += 1
                else:
                    attempt_counter = 0
                    print("No giardia cases in notification queue.", "current_iteration:", loop.n)
                    break
                    
        except Exception as e:
            error_list.append(str(e))
            error = True
            print(f"Exception occurred: {str(e)}", "current_iteration:", loop.n)
            # A case that raises MID-REVIEW (e.g. a missing field) is a "poison"
            # case: it was never actioned, so it stays in the queue. Advance past
            # it and reset to a clean approval queue so one bad case can't block
            # every case behind it (and a broken page doesn't cascade into more
            # errors). Forward progress is what keeps the pass from spinning.
            n += 1
            try:
                NBS.GoToApprovalQueue()
            except Exception as recover_err:
                print(f"queue recovery after exception failed: {recover_err}")
    
    if len(reviewed_ids) > 0:
        print("ending, printing, saving", "current_iteration:", loop.n, reviewed_ids, reason)
        status = NBS.save_and_print_results("giardia", 
            {
                'Inv ID': reviewed_ids,
                'Action': what_do,
                'Reason': reason
            }, "final")
        if status: 
            print("files saved successfully")
        else:
            print("an error occured.")
    else:
        print("No final results to save.")
    
    with open("patients_to_skip.txt", "w") as patient_writer:
        patient_writer.write("\n".join(patients_to_skip) + "\n")
        
    if error: 
        raise Exception(error_list)

if __name__ == '__main__':
    print("Run bots via start_bots.py (shared Chrome session); direct execution is no longer supported.")
