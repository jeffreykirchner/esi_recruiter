from random import randrange
from datetime import datetime
from tinymce.models import HTMLField
from functools import reduce
from operator import or_

import logging
import pytz

from django.db import models
from django.urls import reverse
from django.contrib.auth.models import User
from django.dispatch import receiver
from django.db.models.signals import post_delete
from django.urls import reverse
from django.db.models import Q, F, Value as V, Count

from main.models import Experiments
from main.models import Parameters
from main.models import RecruitmentParameters
from main.models import Parameters
from main.models import ConsentForm
from main.models import Institutions

import main

#session for an experiment (could last multiple days)
class ExperimentSessions(models.Model):
    experiment = models.ForeignKey(Experiments, on_delete=models.CASCADE, related_name='ES')  
    creator = models.ForeignKey(User, on_delete=models.CASCADE, related_name='ES_d', blank=True, null=True)    #user that created the session
    consent_form = models.ForeignKey(ConsentForm, on_delete=models.CASCADE, null=True, blank=True, related_name='ES_c')    #consent form used for new sessions
    recruitment_params = models.ForeignKey(RecruitmentParameters, on_delete=models.CASCADE, null=True)        #recruitment parameters
    budget = models.ForeignKey(User, on_delete=models.CASCADE, related_name='ES_b', blank=True, null=True)                               #faculty budget for session
   
    canceled = models.BooleanField(default=False)
    invitation_text = HTMLField(default="")                                    #text of email invitation subjects receive
    incident_occurred = models.BooleanField(default=False)                     #irb reportable incident occured 
    special_instructions = models.CharField(max_length=300, default="", blank=True)        #special instructions for subject, ie online zoom meeting

    timestamp = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"ID: {self.id}, Title: {self.experiment.title}"

    class Meta:
        verbose_name = 'Experiment Sessions'
        verbose_name_plural = 'Experiment Sessions'

    #get list of confirmed user emails
    def getConfirmedEmailList(self):

        l = main.models.ExperimentSessionDayUsers.objects.filter(experiment_session_day__experiment_session__id = self.id)\
                                                .filter(confirmed = True)\
                                                .select_related('user')\
                                                .values('user__email','user__id','user__first_name','user__last_name')\
                                                .order_by('user__email')\
                                                .distinct()   


        return [{"user_email": i['user__email'],
                 "user_id":i['user__id'],
                 "user_first_name":i['user__first_name'],
                 "user_last_name":i['user__last_name'],} for i in l ]

    #check if specifed user is in this sessoin
    def checkUserInSession(self,check_user):

        for e in self.ESD.all():
            if e.checkUserInSession(check_user):
                return True

        return False

    #build an invition email given the experiment session
    def getInvitationEmail(self):
        logger = logging.getLogger(__name__)

        p = Parameters.objects.first()
       
        message = ""

        message = str(self.invitation_text)

        message = message.replace("[confirmation link]", p.siteURL)
        message = message.replace("[session length]",self.getSessionDayLengthString())
        message = message.replace("[session date and time]",self.getSessionDayDateString())
        message = message.replace("[on time bonus]","$" + self.experiment.getShowUpFeeString())
        message = message.replace("[contact email]", p.labManager.email)
        message = message.replace("[profile link]",p.siteURL + reverse('profile'))
        message = message.replace("[session id]", str(self.id))       

        return message
    
    #build a cancelation email for this experiment session
    def getCancelationEmail(self):
        p = Parameters.objects.first()

        message = ""

        message = p.cancelationText
        message = message.replace("[session date and time]", self.getSessionDayDateString())
        message = message.replace("[contact email]", p.labManager.email)

        return message

    #add new user to session
    def addUser(self, userID, staffUser, manuallyAdded):
        for esd in self.ESD.all():
            esd.addUser(userID,staffUser,manuallyAdded)  

    #return a new experiment session day user list to add
    def getNewUser(self, userID, staffUser, manuallyAdded):
        return [i.getNewUser(userID, staffUser, manuallyAdded) for i in self.ESD.all() ]

    #get a string of sessions day dates
    def getSessionDayDateString(self):
        tempS = ""

        ESD_list = list(self.ESD.all().order_by("date"))
        ESD_list_length=len(ESD_list)

        for i in ESD_list:
            if tempS != "":
                if ESD_list.index(i) == ESD_list_length-1:
                     tempS += " and "
                else:
                    tempS += ", "
        
            tempS += i.getDateString()
        
        return tempS

    #get a string of sessions day lengths
    def getSessionDayLengthString(self):
        tempS = ""

        ESD_list = list(self.ESD.all().order_by("date"))
        ESD_list_length=len(ESD_list)

        for i in ESD_list:
            if tempS != "":
                if ESD_list.index(i) == ESD_list_length-1:
                     tempS += " and "
                else:
                    tempS += ", "
        
            tempS += i.getLengthString()

        return tempS      

    #setup this session with defualt parameters from related experiment
    def setupRecruitment(self):

        p = self.experiment.recruitment_params_default

        tempP = RecruitmentParameters()
        tempP.setup(p)
        tempP.save()

        self.recruitment_params = tempP
        self.recruitment_params.save()
        self.save()

        return self

    #check if this session can be deleted    
    def allowDelete(self):

        #if subjects have been invited, session cannot be deleted
        if main.models.ExperimentSessionDayUsers.objects.filter(experiment_session_day__experiment_session__id = self.id).count() > 0:
            return False
        else:
            return True
        
        # if self.canceled and 
           

        # ESD = self.ESD.all()    

        # for e in ESD:
        #     if not e.allowDelete():
        #         return False

       # return True

    #check if any of the session days are complete
    def allowEdit(self):
        ESD_complete = self.ESD.filter(complete = True)

        if len(ESD_complete) > 0:
            return False

        return True

    #return a list of all valid users that can participate
    #u_list confine search to list, empty for all subjects
    #checkAlreadyIn checks if a subject is already added to session
    #if testExperiment is greater than 0, use to test valid list if user were to hypothetically participate in that experiment
    #if testsession is greater than 0, use to ""
    def getValidUserList(self, u_list, checkAlreadyIn, testExperiment, testSession, testInstiutionList, printSQL):
        logger = logging.getLogger(__name__)
        logger.info("Get valid user list for session " + str(self))

        # if u_list==[]:
        #     u_list = User.objects.filter(is_active=True).values("id")

        es = self
        es_p = es.recruitment_params
        id =  self.id
        p = Parameters.objects.first()

        experiment_id = es.experiment.id

        #institutions exclude count
        ie_c =  es_p.institutions_exclude.all().count()
        if not es_p.institutions_exclude_all and ie_c > 1:
            ie_c = 1
    
        #institutions include count
        ii_c = es_p.institutions_include.all().count()
        if not es_p.institutions_include_all and ii_c > 1:
            ii_c = 1     

        #experiments exclude count
        ee_c = es_p.experiments_exclude.all().count()
        if not es_p.experiments_exclude_all and ee_c > 1:
            ee_c = 1

        #Experiments include count
        ei_c = es_p.experiments_include.all().count()
        if not es_p.experiments_include_all and ei_c > 1:
            ei_c = 1        

        #institutions include strings
        # institutions_include_user_where_str = ""
        # institutions_include_with_str = ""
        # if ii_c > 0:
        #     institutions_include_user_where_str = '''
        #     --check that subject has been in correct number of insitutions
        #     EXISTS (SELECT 1                                                    
        #         FROM institutions_include_user                
        #         WHERE institutions_include_user.id = auth_user.id) AND 
        #     '''

        #     institutions_include_with_str = f'''
        #     --institutions that a subject should have done already
        #     institutions_include AS (SELECT institutions_id
        #                                 FROM main_recruitment_parameters_institutions_include
        #                                 INNER JOIN main_recruitment_parameters ON main_recruitment_parameters.id = main_recruitment_parameters_institutions_include.recruitment_parameters_id
        #                                 INNER JOIN main_ExperimentSessions ON main_ExperimentSessions.recruitment_params_id = main_recruitment_parameters.id
        #                                 WHERE main_ExperimentSessions.id = {id}),

        #     --table of users that have the correct institution experience
        #     institutions_include_user AS (SELECT user_institutions_past.auth_user_id as id
        #                                     FROM user_institutions_past
        #                                     INNER JOIN institutions_include ON institutions_include.institutions_id = user_institutions_past.institution_id
        #                                     GROUP BY user_institutions_past.auth_user_id
        #                                     HAVING count(user_institutions_past.auth_user_id) >= {ii_c}),
        #     '''
        
        # #institution exclude strings
        # institutions_exclude_user_where_str = ""
        # institutions_exclude_with_str = ""
        # if ie_c > 0:
        #     institutions_exclude_user_where_str ='''
        #         --check if subject has not partipated in institutions they should not have		
        #         NOT EXISTS (SELECT 1                                                    
        #                 FROM institutions_exclude_user                
        #                 WHERE institutions_exclude_user.id = auth_user.id) AND
        #         ''' 
        #     institutions_exclude_with_str = f'''
        #         --institutions that should subject should not have done already
        #         institutions_exclude AS (SELECT institutions_id
        #                                     FROM main_recruitment_parameters_institutions_exclude
        #                                     INNER JOIN main_recruitment_parameters ON main_recruitment_parameters.id = main_recruitment_parameters_institutions_exclude.recruitment_parameters_id
        #                                     INNER JOIN main_ExperimentSessions ON main_ExperimentSessions.recruitment_params_id = main_recruitment_parameters.id
        #                                     WHERE main_ExperimentSessions.id = {id}), 

        #         --table of users that should be excluded based on past history
        #         institutions_exclude_user AS (SELECT user_institutions.auth_user_id as id
        #                                         FROM user_institutions
        #                                         INNER JOIN institutions_exclude ON institutions_exclude.institutions_id = user_institutions.institution_id
        #                                         GROUP BY user_institutions.auth_user_id
        #                                         HAVING count(user_institutions.auth_user_id) >= {ie_c}),
        #         '''

        #Experiments include strings
        # Experiments_include_user_where_str = ""
        # Experiments_include_with_str = ""
        # if ei_c > 0:
        #     Experiments_include_user_where_str = '''
        #     --check that user has been in required Experiments	
        #     EXISTS (SELECT 1                                                    
        #         FROM Experiments_include_user                
        #         WHERE Experiments_include_user.id = auth_user.id) AND
        #     '''

        #     Experiments_include_with_str = f'''
        #     --table of Experiments that a subject should have done already
        #     Experiments_include AS (SELECT Experiments_id
        #                                 FROM main_recruitment_parameters_Experiments_include
        #                                 INNER JOIN main_recruitment_parameters ON main_recruitment_parameters.id = main_recruitment_parameters_Experiments_include.recruitment_parameters_id
        #                                 INNER JOIN main_ExperimentSessions ON main_ExperimentSessions.recruitment_params_id = main_recruitment_parameters.id
        #                                 WHERE main_ExperimentSessions.id = {id}),
            

        #     --table of users that have the correct experiment include experience
        #     Experiments_include_user AS(SELECT user_Experiments_past.user_id as id
        #                                 FROM user_Experiments_past
        #                                 INNER JOIN Experiments_include ON Experiments_include.Experiments_id = user_Experiments_past.Experiments_id
        #                                 GROUP BY user_Experiments_past.user_id
        #                                 HAVING count(user_Experiments_past.user_id) >= {ei_c}),
        #     '''

        # #Experiments exclude strings
        # Experiments_exclude_user_where_str = ""
        # Experiments_exclude_with_str=""
        # if ee_c > 0:
        #     Experiments_exclude_user_where_str = '''
        #     --check that user has not been in excluded Experiments		
        #     NOT EXISTS (SELECT 1                                                    
        #         FROM Experiments_exclude_user                
        #         WHERE Experiments_exclude_user.id = auth_user.id) AND 
        #     '''

        #     Experiments_exclude_with_str = f'''
        #     --Experiments that subject should not have done already
        #     Experiments_exclude AS (SELECT Experiments_id
        #                             FROM main_recruitment_parameters_Experiments_exclude
        #                             INNER JOIN main_recruitment_parameters ON main_recruitment_parameters.id = main_recruitment_parameters_Experiments_exclude.recruitment_parameters_id
        #                             INNER JOIN main_ExperimentSessions ON main_ExperimentSessions.recruitment_params_id = main_recruitment_parameters.id
        #                             WHERE main_ExperimentSessions.id = {id}),

        #     --table of users that have the correct experiment exclude experience
        #     Experiments_exclude_user AS(SELECT user_Experiments.user_id as id
        #                                 FROM user_Experiments
        #                                 INNER JOIN Experiments_exclude ON Experiments_exclude.Experiments_id = user_Experiments.Experiments_id
        #                                 GROUP BY user_Experiments.user_id
        #                                 HAVING count(user_Experiments.user_id) >= {ee_c}),
        #    '''

        #list of users to search for, if empty return all valid users
        users_to_search_for=""
        user_to_search_for_list_str = ""
        user_to_search_for_list_values_str=""
        if len(u_list) > 0:
            logger.info(u_list)
            user_to_search_for_list_str = "("
            for u in u_list:
                if( user_to_search_for_list_str != "("):
                    user_to_search_for_list_str += " , "
                    user_to_search_for_list_values_str +=", "

                user_to_search_for_list_str += str(u['id'])
                user_to_search_for_list_values_str +="(" + str(u['id']) + ")"

            user_to_search_for_list_str += ")"

            users_to_search_for += 'auth_user.id IN ' + user_to_search_for_list_str + ' AND '
        
        # #user Experiments past only
        # user_Experiments_past_str = ""
        # if ei_c > 0:
        #     user_Experiments_past_str= f'''
        #         --table of users and Experiments they have been in or commited to be in
        #         user_Experiments_past AS (SELECT main_Experiments.id as Experiments_id,
        #                                         main_ExperimentSessions.id as ExperimentSessions_id,
        #                                         main_ExperimentSessionDayUsers.user_id as user_id
        #                         FROM main_Experiments
        #                         INNER JOIN main_ExperimentSessions ON main_ExperimentSessions.experiment_id = main_Experiments.id
        #                         INNER JOIN main_ExperimentSessionDays ON main_ExperimentSessionDays.experiment_session_id = main_ExperimentSessions.id
        #                         INNER JOIN main_ExperimentSessionDayUsers ON main_ExperimentSessionDayUsers.experiment_session_day_id = main_ExperimentSessionDays.id
        #                         WHERE main_ExperimentSessions.canceled = FALSE AND
        #                               main_ExperimentSessionDayUsers.attended = TRUE
        #                         '''

        #     if len(u_list) > 0:
        #         user_Experiments_past_str +=f''' AND
        #                             main_ExperimentSessionDayUsers.user_id IN {user_to_search_for_list_str}  
        #             '''

        #     user_Experiments_past_str +='''),'''

        #user Experiments list past and future
        # user_Experiments_str = f'''
        #     --table of users and Experiments they have been in or commited to be in
        #     user_Experiments AS (SELECT main_Experiments.id as Experiments_id,
        #                                     main_ExperimentSessions.id as ExperimentSessions_id,
        #                                     main_ExperimentSessionDayUsers.user_id as user_id
        #                     FROM main_Experiments
        #                     INNER JOIN main_ExperimentSessions ON main_ExperimentSessions.experiment_id = main_Experiments.id
        #                     INNER JOIN main_ExperimentSessionDays ON main_ExperimentSessionDays.experiment_session_id = main_ExperimentSessions.id
        #                     INNER JOIN main_ExperimentSessionDayUsersn.models.ExperimentSessionDayUsers.experiment_session_day_id = main_ExperimentSessionDays.id
        #                     WHERE main_ExperimentSessions.canceled = FALSE AND
        #                           (main_ExperimentSessionDayUsers.attended = TRUE OR
        #                             (main_ExperimentSessionDayUsers.confirmed = TRUE AND 
        #                              main_ExperimentSessionDays.date_end BETWEEN CURRENT_TIMESTAMP AND '{self.getLastDate()}'))
        #                     '''

        # if len(u_list) > 0:
        #     user_Experiments_str +=f''' AND
        #                           main_ExperimentSessionDayUsers.user_id IN {user_to_search_for_list_str}  
        #         '''

        # if testExperiment > 0:
        #     user_Experiments_str +=f'''
        #                             --add test experiment and session in to check if violation occurs
        #                             UNION   
        #                             SELECT {testExperiment} as Experiments_id,
        #                                    {testSession} as ExperimentSessions_id, 
        #                                    v.user_id as user_id
		#                             FROM (VALUES {user_to_search_for_list_values_str}) AS v(user_id)
        #                             '''
        # user_Experiments_str +='''),'''                            

        #list of institutions subject has been in in the past
        # user_institutions_past_str=""
        # if ii_c > 0:
        #     user_institutions_past_str =f'''
        #     -- table of users and institutions they have been in past
        #     user_institutions_past AS (SELECT DISTINCT main_institutions.id as institution_id,
        #                                                --main_institutions.name AS institution_name,
        #                                                main_ExperimentSessionDayUsers.user_id AS auth_user_id
        #                         FROM main_institutions
        #                         INNER JOIN main_ExperimentsInstitutions ON main_ExperimentsInstitutions.institution_id = main_institutions.id
        #                         INNER JOIN main_Experiments ON main_Experiments.id = main_ExperimentsInstitutions.experiment_id
        #                         INNER JOIN main_ExperimentSessions ON main_ExperimentSessions.experiment_id = main_Experiments.id
        #                         INNER JOIN main_ExperimentSessionDays ON main_ExperimentSessionDays.experiment_session_id = main_ExperimentSessions.id
        #                         INNER JOIN main_ExperimentSessionDayUsers ON main_ExperimentSessionDayUsers.experiment_session_day_id = main_ExperimentSessionDays.id
        #                         WHERE main_ExperimentSessions.canceled = FALSE AND
        #                               main_ExperimentSessionDayUsers.attended = TRUE AND            
        #                               main_institutions.id = main_ExperimentsInstitutions.institution_id
        #     '''

        #     if len(u_list) > 0:
        #         user_institutions_past_str +=f''' AND       
        #                                main_ExperimentSessionDayUsers.user_id IN {user_to_search_for_list_str} 
        #             '''
        #     user_institutions_past_str +='''),'''

        # #list of institutions subject has been in or are commited to be in in the future
        # user_institutions_str=""
        # if ie_c > 0:
        #     user_institutions_str =f'''
        #     -- table of users and institutions they have been in 
        #     user_institutions AS (SELECT DISTINCT main_institutions.id as institution_id,
        #                                     --main_institutions.name AS institution_name,
        #                                     main_ExperimentSessionDayUsers.user_id AS auth_user_id
        #                         FROM main_institutions
        #                         INNER JOIN main_ExperimentsInstitutions ON main_ExperimentsInstitutions.institution_id = main_institutions.id
        #                         INNER JOIN main_Experiments ON main_Experiments.id = main_ExperimentsInstitutions.experiment_id
        #                         INNER JOIN main_ExperimentSessions ON main_ExperimentSessions.experiment_id = main_Experiments.id
        #                         INNER JOIN main_ExperimentSessionDays ON main_ExperimentSessionDays.experiment_session_id = main_ExperimentSessions.id
        #                         INNER JOIN main_ExperimentSessionDayUsers ON main_ExperimentSessionDayUsers.experiment_session_day_id = main_ExperimentSessionDays.id
        #                         WHERE main_ExperimentSessions.canceled = FALSE AND
        #                                (main_ExperimentSessionDayUsers.attended = TRUE OR
        #                                  (main_ExperimentSessionDayUsers.confirmed = TRUE AND 
        #                                 main_ExperimentSessionDays.date_end BETWEEN CURRENT_TIMESTAMP AND '{self.getLastDate()}') AND            
        #                                 main_institutions.id = main_ExperimentsInstitutions.institution_id)
        #     '''

        #     if len(u_list) > 0:
        #         user_institutions_str +=f''' AND       
        #                                main_ExperimentSessionDayUsers.user_id IN {user_to_search_for_list_str} 
        #             '''
            
        #     if testExperiment > 0:
        #         for i in testInstiutionList:
        #             user_institutions_str +=f'''
        #                             --add test institutions in to check if violation occurs
        #                             UNION   
        #                             SELECT {i} as institution_id,
        #                                    v.user_id as auth_user_id
		#                             FROM (VALUES {user_to_search_for_list_values_str}) AS v(user_id)
        #                             '''
        #     user_institutions_str +='''),'''

        str1=f'''          	  									
            WITH

            --table of subject types required in session
            subject_type_include AS (SELECT subject_types_id
                                        FROM main_recruitment_parameters_subject_type
                                        INNER JOIN main_recruitment_parameters ON main_recruitment_parameters.id = main_recruitment_parameters_subject_type.recruitment_parameters_id
                                        INNER JOIN main_ExperimentSessions ON main_ExperimentSessions.recruitment_params_id = main_recruitment_parameters.id
                                        WHERE main_ExperimentSessions.id = {id})

            SELECT                 		
            
            auth_user.id,
            auth_user.last_name,
            auth_user.first_name

            FROM auth_user

            INNER JOIN main_profile ON main_profile.user_id = auth_user.id

            WHERE 
            auth_user.is_active = TRUE  AND                                  --acount is activated
            auth_user.is_staff = FALSE AND                                   --subject cannot be an admin memeber
            main_profile.blackballed = FALSE AND                             --subject has not been blackballed  
            main_profile.type_id = 2 AND                                     --only subjects 
            main_profile.email_confirmed = 'yes' AND                          --the email address has been confirmed
            
            {users_to_search_for}

            --user's subject type is on the list
            EXISTS(SELECT 1                                                   
                    FROM subject_type_include	
                    WHERE main_profile.subject_type_id = subject_type_include.SubjectTypes_id) AND 

            main_profile.paused = FALSE                                      --check that the subject has not paused their account
            '''

        #str1 = str1.replace("10256","%s")

        #logger.info(str1)

        users = User.objects.raw(str1) #institutions_exclude_str,institutions_include_str,Experiments_exclude_str,Experiments_include_str

        #log sql statement
        if printSQL:
            logger.info(users)

        time_start = datetime.now()
        u_list = list(users)
        time_end = datetime.now()
        time_span = time_end-time_start

        logger.info("SQL Run time: " + str(time_span.total_seconds()))

        return u_list

    #gets the valid list from getValidUserList then clean it based on future confermations
    #max_user_count max number of users to return, randomize otherwise
    def getValidUserList_forward_check(self, u_list, checkAlreadyIn, testExperiment, testSession, testInstiutionList, printSQL, max_user_count):
        logger = logging.getLogger(__name__)

        start_time = datetime.now()

        user_list_valid_clean=[]

        #valid list based on current experience
        #user_list_valid = self.getValidUserList(u_list, checkAlreadyIn, testExperiment, testSession, testInstiutionList, printSQL) 

    
        user_list_valid = User.objects.filter(is_active = True)\
                                      .filter(is_staff = False)\
                                      .filter(profile__blackballed = False)\
                                      .filter(profile__type_id = 2)\
                                      .filter(profile__email_confirmed = 'yes')\
                                      .filter(profile__paused = False)\
                                      .filter(profile__subject_type__in = self.recruitment_params.subject_type.all())     

        if len(u_list) > 0:
            user_list_valid = user_list_valid.filter(id__in=[u['id'] for u in u_list])
        
        # Random selection below needs a mutable list. Keep the constraints in SQL until here.
        candidates = self.getValidUserListDjango(
            user_list_valid, checkAlreadyIn, testExperiment, testSession, testInstiutionList, printSQL
        )
        user_list_valid = list(candidates.select_related("profile"))

        if max_user_count == 0:
            max_user_count = len(user_list_valid)

        first_date = self.getFirstDate()
        i_list = self.experiment.institution.values_list("id", flat=True)
        experiment_id = self.experiment.id

        while len(user_list_valid_clean) < max_user_count and len(user_list_valid)>0:
            n = randrange(0, len(user_list_valid))

            u = user_list_valid.pop(n)
            
            if not u.profile.check_for_future_constraints(self, first_date, i_list, experiment_id):
                user_list_valid_clean.append(u)

        logger.info(f'getValidUserList_forward_check run time: {datetime.now() - start_time}')
        
        return user_list_valid_clean

    def getValidUserListDjango(self, u_list, checkAlreadyIn, testExperiment, testSession, testInstiutionList, printSQL):
        """Narrow the candidate User queryset without loading the users between checks."""
        checks = [
            (self.getValidUserList_gender,),
            (self.getValidUserList_sex,),
            (self.getValidUserList_check_allow_list,),
            (self.getValidUserList_school_exclude, testExperiment),
            (self.getValidUserList_school_include, testExperiment),
            (self.getValidUserList_check_experience, testExperiment),
            (self.getValidUserList_trait_constraints, testExperiment),
            (self.getValidUserList_trait_constraints_exclude, testExperiment),
            (self.getValidUserList_date_time_overlap, testSession),
            (self.getValidUserList_check_now_show_block,),
            (self.getValidUserList_check_multi_participations, testSession),
            (self.getValidUserList_check_institution_experience_exclude, testInstiutionList),
            (self.getValidUserList_check_institution_experience_include, testInstiutionList),
            (self.getValidUserList_check_experiment_experience_exclude, testExperiment),
        ]
        if checkAlreadyIn:
            checks.insert(0, (self.getValidUserList_not_already_in_session,))

        for check, *args in checks:
            filtered = check(u_list, *args)
            # Disabled checks return the same queryset. Only probe after a new filter.
            if filtered is not u_list and not filtered.exists():
                return filtered.none()
            u_list = filtered

        # No early exit is needed after the final constraint.
        return self.getValidUserList_check_experiment_experience_include(u_list, testExperiment)

    def getValidUserList_school_exclude(self, u_list, testExperiment):
        if not self.recruitment_params.schools_exclude_constraint:
            return u_list

        filters = main.models.EmailFilters.objects.filter(
            schools__in=self.recruitment_params.schools_exclude.all()
        )
        return u_list.exclude(profile__email_filter__in=filters)

    def getValidUserList_school_include(self, u_list, testExperiment):
        if not self.recruitment_params.schools_include_constraint:
            return u_list

        filters = main.models.EmailFilters.objects.filter(
            schools__in=self.recruitment_params.schools_include.all()
        )
        return u_list.filter(profile__email_filter__in=filters)

    def getValidUserList_trait_constraints(self, u_list, testExperiment):
        return self._filter_traits(u_list, include=True)

    def getValidUserList_trait_constraints_exclude(self, u_list, testExperiment):
        return self._filter_traits(u_list, include=False)

    def _filter_traits(self, users, *, include):
        constraints = self.recruitment_params.trait_constraints.filter(include_if_in_range=include)
        ranges = {c.trait_id: (c.min_value, c.max_value) for c in constraints}
        if not ranges:
            return users

        # Match each value against the range for that same trait.
        in_range = reduce(or_, (Q(trait_id=trait, value__range=bounds)
                                for trait, bounds in ranges.items()))
        matches = main.models.profile_trait.objects.filter(in_range).order_by().values("my_profile__user_id")
        if not include:
            return users.exclude(pk__in=matches)

        if self.recruitment_params.trait_constraints_require_all:
            matches = matches.alias(matched=Count("trait_id", distinct=True)).filter(matched=len(ranges))
        return users.filter(pk__in=matches)

    def getValidUserList_date_time_overlap(self, u_list, testSession):
        overlaps = [Q(date__lte=day.date_end, date_end__gte=day.date)
                    for day in self.ESD.filter(enable_time=True)]
        if not overlaps:
            return u_list

        active = Q(experiment_session__canceled=False)
        if testSession > 0:
            active |= Q(experiment_session_id=testSession)

        days = main.models.ExperimentSessionDays.objects.filter(
            active, reduce(or_, overlaps), enable_time=True
        ).exclude(experiment_session=self)
        confirmed = main.models.ExperimentSessionDayUsers.objects.filter(
            experiment_session_day__in=days, confirmed=True
        )
        return u_list.exclude(pk__in=confirmed.values("user_id"))

    def getValidUserList_check_experience(self, u_list, testExperiment):
        if not self.recruitment_params.experience_constraint:
            return u_list

        minimum = self.recruitment_params.experience_min
        maximum = self.recruitment_params.experience_max
        if testExperiment:
            minimum -= 1
            maximum -= 1

        upcoming = Q(ESDU__confirmed=True,
                     ESDU__experiment_session_day__date__gte=datetime.now(pytz.UTC),
                     ESDU__experiment_session_day__date__lte=self.getLastDate(),
                     ESDU__experiment_session_day__experiment_session__canceled=False)
        experience = Count(
            "ESDU__experiment_session_day__experiment_session__experiment",
            distinct=True,
            filter=(Q(ESDU__attended=True) | upcoming) & ~Q(ESDU__experiment_session_day__experiment_session=self),
        )
        return u_list.alias(session_count=experience).filter(session_count__range=(minimum, maximum))

    def getValidUserList_check_now_show_block(self, u_list):
        return u_list.exclude(pk__in=main.globals.get_now_show_blocks())

    def getValidUserList_check_allow_list(self, u_list):
        allowed = self.recruitment_params.allowed_list
        if not allowed:
            return u_list
        return u_list.filter(pk__in=allowed)

    def getValidUserList_gender(self, u_list):
        return u_list.filter(profile__gender__in=self.recruitment_params.gender.all())

    def getValidUserList_sex(self, u_list):
        sexes = self.recruitment_params.sex.all()
        if not sexes.exists():
            return u_list
        return u_list.filter(profile__sex__in=sexes)

    def getValidUserList_not_already_in_session(self, u_list):
        invited = main.models.ExperimentSessionDayUsers.objects.filter(experiment_session_day__experiment_session=self)
        return u_list.exclude(pk__in=invited.values("user_id"))

    def getValidUserList_check_multi_participations(self, u_list, testSession):
        if self.recruitment_params.allow_multiple_participations:
            return u_list

        first_date = self.getFirstDate()
        if testSession > 0:
            earlier = self.experiment.ES.filter(pk=testSession).first()
            if earlier and earlier.getFirstDate() < first_date:
                return u_list.none()

        confirmed = Q(confirmed=True, experiment_session_day__date__lte=first_date,
                      experiment_session_day__complete=False)
        participants = main.models.ExperimentSessionDayUsers.objects.filter(
            Q(attended=True) | confirmed,
            experiment_session_day__experiment_session__experiment_id=self.experiment_id,
            experiment_session_day__experiment_session__canceled=False,
            bumped=False,
        ).exclude(experiment_session_day__experiment_session=self)
        return u_list.exclude(pk__in=participants.values("user_id"))

    def getValidUserList_check_institution_experience_exclude(self, u_list, testInstiutionList):
        params = self.recruitment_params
        return self._filter_history(
            u_list, "experiment__institution", params.institutions_exclude,
            require_all=params.institutions_exclude_all, exclude=True, pending=testInstiutionList,
        )

    def getValidUserList_check_institution_experience_include(self, u_list, testInstiutionList):
        params = self.recruitment_params
        return self._filter_history(
            u_list, "experiment__institution", params.institutions_include,
            require_all=params.institutions_include_all, exclude=False,
        )

    def getValidUserList_check_experiment_experience_exclude(self, u_list, testExperiment):
        params = self.recruitment_params
        return self._filter_history(
            u_list, "experiment", params.experiments_exclude,
            require_all=params.experiments_exclude_all, exclude=True,
            pending=[testExperiment] if testExperiment > 0 else [],
        )

    def getValidUserList_check_experiment_experience_include(self, u_list, testExperiment):
        params = self.recruitment_params
        return self._filter_history(
            u_list, "experiment", params.experiments_include,
            require_all=params.experiments_include_all, exclude=False,
        )

    def _filter_history(self, users, relation, targets, *, require_all, exclude, pending=()):
        """Filter by any or all of the specified experiments or institutions."""
        required = set(targets.values_list("pk", flat=True))
        if not required:
            return users

        participation = Q(attended=True)
        if exclude:
            # The proposed booking counts for every candidate, only for exclusions.
            proposed = required.intersection(pending)
            if proposed:
                required -= proposed
                if not require_all or not required:
                    return users.none()

            participation |= Q(confirmed=True, experiment_session_day__date_end__gte=datetime.now(pytz.UTC))

        field = "experiment_session_day__experiment_session__" + relation
        matches = main.models.ExperimentSessionDayUsers.objects.filter(
            participation,
            bumped=False,
            experiment_session_day__date_end__lte=self.getFirstDate(),
            experiment_session_day__experiment_session__canceled=False,
            **{field + "__in": required},
        ).exclude(experiment_session_day__experiment_session=self).values("user_id")

        if require_all:
            matches = matches.alias(matched=Count(field, distinct=True)).filter(matched=len(required))
        if exclude:
            return users.exclude(pk__in=matches)
        return users.filter(pk__in=matches)

    #return true if all session days are complete
    def getComplete(self):
        esd_not_complete = self.ESD.filter(complete = False)

        if esd_not_complete:
            return False
        else:
            return True

    #get the number of hours until the first session starts
    def hoursUntilFirstStart(self):
        esd = self.ESD.order_by('date').first()

        return esd.hoursUntilStart() if esd else 0
    
    #number of confirmed subjects
    def getConfirmedCount(self):
        logger = logging.getLogger(__name__)
        #logger.info("Confirmed count")    
        

        esd = self.ESD.order_by('date').first()

        if esd:
            esdu_confirmed_count = main.models.ExperimentSessionDayUsers.objects.filter(experiment_session_day__id=esd.id,
                                                                                           confirmed = True)\
                                                                                    .count()
            #logger.info(esdu_confirmed_count)
            return esdu_confirmed_count
        else:
            logger.info("Confirmed count error, no session days found") 
            return 0
    
        #number of confirmed subjects
    def getAttendedCount(self):
        logger = logging.getLogger(__name__)
        #logger.info("Confirmed count")    
        

        esd = self.ESD.order_by('date').first()

        if esd:
            esdu_confirmed_count = main.models.ExperimentSessionDayUsers.objects.filter(experiment_session_day__id=esd.id,
                                                                                           attended = True)\
                                                                                    .count()
            #logger.info(esdu_confirmed_count)
            return esdu_confirmed_count
        else:
            logger.info("Confirmed count error, no session days found") 
            return 0

    #return true if session is full
    def getFull(self):
        logger = logging.getLogger(__name__)

        return True if self.getConfirmedCount() >= self.recruitment_params.registration_cutoff else False
    
    #return the first date of the session
    def getFirstDate(self):
        logger = logging.getLogger(__name__)
        logger.info("Get first session day date, session:" + str(self.id))

        d = self.ESD.all().order_by('date').first().date

        logger.info(d)

        return d
    
    #return the last date of the session
    def getLastDate(self):
        logger = logging.getLogger(__name__)
        logger.info("Get last session day date, session:" + str(self.id))

        d = self.ESD.all().order_by('-date').first().date

        logger.info(d)

        return d

    #return the last session day
    def getLastSessionDay(self):
        logger = logging.getLogger(__name__)
        
        d = self.ESD.all().order_by('-date').first()

        logger.info(d)

        return d

    #json sent to subject screen
    def json_subject(self, u):
        logger = logging.getLogger(__name__)
        logger.info("json subject, session:" + str(self.id))

        esdu = main.models.ExperimentSessionDayUsers.objects.filter(experiment_session_day__experiment_session__id = self.id,
                                                                       user__id = u.id)\
                                                                .order_by('experiment_session_day__date')\
                                                                .first()

        #check that other experience is not invaldating this session if not confirmed  
        user_list_valid_check = True

        if not esdu.confirmed:
            #user_list_valid = self.getValidUserList([{'id':u.id}],False,0,0,[],False)

            user_list_valid = self.getValidUserList_forward_check([{'id':u.id}],False,0,0,[],False,1)

            if not u in user_list_valid:
                user_list_valid_check=False

        #check that accepting this experiment will not invalidate other accepted experiments if not confirmed
        user_list_valid2_check=True
       
        if not esdu.confirmed:
            user_list_valid2_check = not u.profile.check_for_future_constraints(self,
                                                                                self.getFirstDate(),
                                                                                self.experiment.institution.values_list("id", flat=True),
                                                                                self.experiment.id)                  
        
        return{
            "id":self.id,                                  
            "experiment_session_days" : [{"id" : esd.id,
                                          "date" : esd.date,
                                          "date_end" : esd.date_end,
                                          "date_html" : esd.getDateStringHTML(),
                                          "enable_time" : 1 if esd.enable_time else 0,
                                          "length" : esd.length,
                                          "hours_until_start": esd.hoursUntilStart(),
                                          "hours_until_start_str":  esd.hoursUntilStartHTML(),
                                          } for esd in self.ESD.all().annotate(first_date=models.Min('date'))
                                                                     .order_by('-first_date')
                                        ],
            "canceled":self.canceled,
            "consented" : u.profile.check_for_consent_attended(self.consent_form),
            "confirmed" : esdu.confirmed if esdu else False,
            "consent_form":self.consent_form.json() if self.consent_form else None,
            "hours_until_first_start": self.hoursUntilFirstStart(),
            "full": self.getFull(),
            "survey":self.experiment.survey,
            "valid" : False if not user_list_valid_check or not user_list_valid2_check else True,
            "special_instructions":self.special_instructions,
        }
    
    #get session days attached to this session
    def json_esd(self,getUnConfirmed):
        return{          
            "experiment_session_days" : [esd.json(getUnConfirmed) for esd in self.ESD.all().annotate(first_date=models.Min('date'))
                                                                                           .order_by('-first_date')],
            "invitationText" : self.getInvitationEmail(),
            "confirmedEmailList" : self.getConfirmedEmailList(),
            "confirmedCount":self.getConfirmedCount(),           
        }

    #get some of the json object
    def json_min(self):
       
        return{
            "id":self.id,
            "complete":self.getComplete(),   
            "canceled":self.canceled, 
            "creator": self.creator.profile.json_min() if self.creator else None,     
            "special_instructions":self.special_instructions,               
            "experiment_session_days" : [esd.json_min() for esd in self.ESD.all().annotate(first_date=models.Min('date'))
                                                                                 .order_by('-first_date')],
            "allow_delete": self.allowDelete(),         
        }

    #get full json object
    def json(self):
        #days_list = self.ESD.order_by("-date").prefetch_related('ESDU_b')
        
        return{
            "id" : self.id,            
            "experiment" : self.experiment.id,
            "canceled" : self.canceled,
            "incident_occurred" : 1 if self.incident_occurred else 0,
            "consent_form" : self.consent_form.id if self.consent_form else None,
            "consent_form_full" : self.consent_form.json() if self.consent_form else None,
            "budget" : self.budget.id if self.budget else None,
            "budget_full" : self.budget.profile.json_min() if self.budget else None,
            "experiment_session_days" : [esd.json(False) for esd in self.ESD.all().annotate(first_date=models.Min('date')).order_by('-first_date')],
            "invitationText" : self.getInvitationEmail(),
            "invitationRawText" : self.invitation_text,
            "cancelationText" : self.getCancelationEmail(),
            "confirmedEmailList" : self.getConfirmedEmailList(),
            "messageCount" : self.experiment_session_messages.count(),
            "invitationCount" : self.experiment_session_invitations.count(),
            "allowDelete" : self.allowDelete(),
            "allowEdit" : self.allowEdit(),
            "confirmedCount" : self.getConfirmedCount(),
            "creator" : self.creator.profile.json_min() if self.creator else None,
            "special_instructions" : self.special_instructions,
        }

#delete recruitment parameters when deleted
@receiver(post_delete, sender=ExperimentSessions)
def post_delete_recruitment_params(sender, instance, *args, **kwargs):
    if instance.recruitment_params: # just in case user is not specified
        instance.recruitment_params.delete()