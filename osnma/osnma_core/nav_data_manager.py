#
# Copyright © European Union 2022
#
# Licensed under the EUPL, Version 1.2 or – as soon they will be approved by
# the European Commission - subsequent versions of the EUPL (the "Licence");
# You may not use this work except in compliance with the Licence.
# You may obtain a copy of the Licence at:
# https://joinup.ec.europa.eu/collection/eupl/eupl-text-eupl-12
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the Licence is distributed on an "AS IS" basis,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#
# See the Licence for the specific language governing permissions and limitations under the Licence.
#

######## imports ########
from osnma.receiver.satellite import GAL_BAND, DataFormat
from osnma.structures.adkd import adkd_masks
from osnma.structures.mack_structures import TagAndInfo
from osnma.cryptographic.gst_class import GST
from osnma.utils.config import Config
from osnma.utils.status_logger import StatusLogger
from osnma.utils.exceptions import StoppedAtFAF, ReedSolomonRecoveryError
from osnma.utils.reed_solomon_recovery import REED_SOLOMON_WORDS, ReedSolomonRecovery

from bitstring import BitArray

######## logger ########
import osnma.utils.logger_factory as log_factory
logger = log_factory.get_logger(__name__)


ADKD0 = 0
ADKD4 = 4
ADKD12 = 12

WORDS_PER_ADKD = {0: [1, 2, 3, 4, 5],
                  12: [1, 2, 3, 4, 5],
                  4: [6, 10]}


class AuthenticatedData:

    auth_message = 'AUTHENTICATED: ADKD {adkd:02} - Satellite {satellite:02} {iod} ' \
                   '\n\t\t GST SF {gst_start}  to  GST SF {gst_last} ' \
                   '\n\t\t {words} \n'

    def __init__(self, tag: TagAndInfo):
        self.acc_length = len(tag.tag_value)
        self.start_gst = tag.gst_subframe
        self.last_gst = self.start_gst
        self.iod = tag.nav_data.iod if tag.adkd.uint != 4 else None
        self.new_tags = True
        self.log_message = self._generate_message(tag.adkd.uint, tag.prn_d.uint, self.iod)
        self.prn_d = tag.prn_d.uint
        self.adkd = tag.adkd.uint

    def _generate_message(self, adkd: int, prn_d: int, iod: BitArray) -> str:
        if iod is None:
            iod_message = ""
        else:
            iod_message = f"- IOD {self.iod}"

        words_message = "Words "
        for word in WORDS_PER_ADKD[adkd]:
            words_message += f"{word}, "
        words_message = words_message[:-2]

        auth_message = self.auth_message.format(adkd=adkd, satellite=prn_d,
                                                iod=iod_message, words=words_message,
                                                gst_start='{gst_start}', gst_last='{gst_last}')
        return auth_message

    def add_tag(self, tag: TagAndInfo):
        self.acc_length += len(tag.tag_value)
        self.last_gst = tag.gst_subframe
        self.new_tags = True

    def log_authenticated(self):
        gst_start = f"{self.start_gst}"
        gst_last = f"{self.last_gst}"
        logger.info(self.log_message.format(gst_start=gst_start, gst_last=gst_last))

    def get_json(self) -> dict:
        return {'iod': None if self.adkd == 4 else self.iod.bin, 'start_gst': [self.start_gst.wn, self.start_gst.tow],
                'last_gst': [self.last_gst.wn, self.last_gst.tow], 'acc_length': self.acc_length}

    def __repr__(self):
        return f"{{acc_length: {self.acc_length}, start_gst: {self.start_gst}, " \
               f"last_gst: {self.last_gst}, iod: {self.iod}, new_tags: {self.new_tags}}}"


class ADKDDataManager:
    ADKD_MASKS = adkd_masks

    def __init__(self, adkd: int, svid: int):
        self.adkd = adkd
        self.svid = svid

    def _get_adkd_data_from_word(self, full_page: BitArray, word_type: int):
        mask_start, mask_end  = self.ADKD_MASKS[self.adkd]['adkd'][word_type]['bits']
        adkd_word_data = full_page[mask_start:mask_end]
        return adkd_word_data

    def add_word(self, word_type: int, data: BitArray, gst_page: GST):
        pass

    def get_nav_data(self, tag: TagAndInfo):
        pass


class ADKD0DataBlock:

    def __init__(self, gst_start: GST):
        self.gst_start = gst_start
        self.iod: BitArray | None = None
        self.words: dict[int, BitArray] = {}
        self.nav_data_stream: BitArray | None = None
        self.last_gst_updated = gst_start
        self.gst_completed = GST()
        self.last_cop = 0
        self.last_cop_gst = GST(wn=0, tow=0)

    def __repr__(self):

        gst_completed_msg = ''
        if self.gst_completed:
            gst_completed_msg = f" gst_completed: {self.gst_completed},"

        msg = f"gst_start: {self.gst_start}, iod: {self.iod}, words: {self.words}\n\t" \
              f"last_gst_updated: {self.last_gst_updated},{gst_completed_msg} last_cop: {self.last_cop} {self.last_cop_gst}\n\t"

        return msg

    def add_word(self, word_type: int, data: BitArray, gst_page: GST):
        self.last_gst_updated = gst_page
        if word_type != 5:
            self.iod = data[:10]
        word_changed = self.words.get(word_type) != data
        self.words[word_type] = data
        if len(self.words) == 5 and (not self.gst_completed or word_changed):
            # The stream follows the words. A complete block whose word is replaced by another value is new data:
            # it is as old as this change, which is what the TS test compares with the disclosure of the key.
            self.gst_completed = gst_page
            self._compute_data_stream()

    def get_word(self, word_type: int) -> BitArray | None:
        return self.words.get(word_type)

    def _compute_data_stream(self):
        data_stream = BitArray()
        for i in range(1, 6):
            data_stream.append(self.words[i])
        self.nav_data_stream = data_stream


class ADKD0DataManager(ADKDDataManager):

    def __init__(self, svid: int):
        super().__init__(ADKD0, svid)
        self.adkd0_data_blocks: list[ADKD0DataBlock] = []
        self.satellite_has_ced = False

    def __repr__(self):
        return f"\n\t{self.adkd0_data_blocks}\n"

    def _iod_unambiguous(self, gst_page: GST) -> bool:
        """
        Checks if we have received a Word Type with IOD during this subframe so the Word Type 5 can be linked.
        self.adkd0_data_blocks must not be empty
        """
        last_adkd0_block = self.adkd0_data_blocks[-1]
        if gst_page.subframe == last_adkd0_block.last_gst_updated.subframe:
            return True
        return False

    def _is_new_adkd0_data_block(self, iod: BitArray, gst_page: GST) -> bool:
        if len(self.adkd0_data_blocks) == 0:
            return True
        if self.adkd0_data_blocks[-1].iod != iod:
            return True
        if gst_page - self.adkd0_data_blocks[-1].last_gst_updated > GST(tow=4*60*60):
            # The IOD may be the same after 4 hours of data due to rotation of nav messages
            return True

    def _clean_old_data(self):
        """
        If a data block has no gst_completed value and there is new data in the list, we can delete the old data because
        it will never complete.
        """
        previous_block_not_complete = False
        for idx, data_block in enumerate(list(self.adkd0_data_blocks)):
            if previous_block_not_complete:
                self.adkd0_data_blocks.pop(idx-1)
            if not data_block.gst_completed:
                previous_block_not_complete = True

    def _handle_word_type_5(self, word_5_data: BitArray, gst_page: GST):
        if len(self.adkd0_data_blocks) == 0:
            # Not initialized, cant link WT5
            return

        if not self._iod_unambiguous(gst_page):
            # Cant ensure WT5 belongs to this data IOD
            return

        last_adkd0_block = self.adkd0_data_blocks[-1]
        last_word_type_5 = last_adkd0_block.get_word(5)

        if last_word_type_5 is None:
            self.adkd0_data_blocks[-1].add_word(5, word_5_data, gst_page)
        elif last_word_type_5 != word_5_data:
            # Create new ADKD0Data block with updated GST and same old data.
            # Update the old data to updated on the previous subframe
            # TODO: Due to a bug in DV bits, sometimes there is a change in WT5 not reflected in COP. Keep track of COP.
            last_adkd0_block.last_gst_updated = (gst_page - (gst_page % 30) - 1)
            new_adkd0data_block = ADKD0DataBlock(gst_page)
            new_adkd0data_block.iod = last_adkd0_block.iod
            new_adkd0data_block.words = dict(last_adkd0_block.words)
            new_adkd0data_block.add_word(5, word_5_data, gst_page)
            self.adkd0_data_blocks.append(new_adkd0data_block)

    def _check_ced(self):
        if not self.satellite_has_ced:
            self.satellite_has_ced = any([adkd_data for adkd_data in self.adkd0_data_blocks if adkd_data.gst_completed])

    def add_word(self, word_type: int, page: BitArray, gst_page: GST):

        StatusLogger.log_nav_data(self.svid, self.adkd, word_type)
        adkd_data = self._get_adkd_data_from_word(page, word_type)
        if word_type != 5:
            iod = adkd_data[:10]
            StatusLogger.log_nav_data_iod(self.svid, iod)
            if self._is_new_adkd0_data_block(iod, gst_page):
                new_adkd0 = ADKD0DataBlock(gst_page)
                new_adkd0.add_word(word_type, adkd_data, gst_page)
                self.adkd0_data_blocks.append(new_adkd0)
            else:
                self.adkd0_data_blocks[-1].add_word(word_type, adkd_data, gst_page)
        else:
            self._handle_word_type_5(adkd_data, gst_page)

        self._clean_old_data()
        self._check_ced()

    def get_nav_data(self, tag: TagAndInfo) -> ADKD0DataBlock | None:
        data = None
        tag_data_gst_sf_limit = tag.gst_subframe-30*tag.cop.uint
        gst_start_tesla_key = tag.tesla_key.gst_start

        for nav_data in self.adkd0_data_blocks:
            if not nav_data.gst_completed:
                break  # TODO: continue?
            if tag_data_gst_sf_limit <= nav_data.gst_start < tag.gst_subframe:
                # Data received inside COP range, check TS and proceed
                if nav_data.gst_completed >= gst_start_tesla_key - Config.TS:
                    # Completed after TS, do not use. The leading edge of both key and the data is used.
                    # [WT1][WT3][WT5]..|........[Tesla Key 128bits]
                    # 29   27   25              0                   TS value to use previous subframe if possible
                    data = None
                    break
                data = nav_data
                break
            elif nav_data.gst_start < tag_data_gst_sf_limit < nav_data.last_gst_updated:
                # Case with COP saturated at 15 and data from the satellite still updated in COP limit
                data = nav_data
                break

        if data is None and tag.prn_a != tag.prn_d and len(self.adkd0_data_blocks) >= 1:
            # Last check: cross-auth tag for a satellite we lost view but the data may still be valid
            last_data_block = self.adkd0_data_blocks[-1]
            if (tag.cop.uint >= last_data_block.last_cop and last_data_block.gst_start < tag.gst_subframe
                    and last_data_block.last_cop_gst > tag.gst_subframe - last_data_block.last_cop*30):
                # Only if the COP is equal or higher (no reset in data) AND
                # we are sure there's not enough time to get to the same COP with new data.
                data = last_data_block

        return data

    def update_gst_start_with_cop(self, tag: TagAndInfo):
        """
        Checks if there's data for that COP. If there is, update the GST Start to the max value cop indicates.
        """
        if len(self.adkd0_data_blocks) > 0:
            last_data_block = self.adkd0_data_blocks[-1]
            gst_cop_start = tag.gst_subframe - tag.cop.uint * 30
            if gst_cop_start < last_data_block.gst_start < tag.gst_subframe:
                logger.debug(f"SVID {self.svid} Updated gst start from {last_data_block.gst_start} to {gst_cop_start}"
                             f" using{' FLX' if tag.is_flx else ''} {tag}. Data block: {last_data_block}")
                last_data_block.gst_start = gst_cop_start


class ADKD4DataBlock:
    def __init__(self, gst_start: GST, nav_data_stream: BitArray):
        self.gst_start = gst_start
        self.nav_data_stream = nav_data_stream

class ADKD4SingleWord:

    def __init__(self, gst_start: GST, data: BitArray):
        self.gst_start = gst_start
        self.last_gst_updated = gst_start
        self.data = data

    def __repr__(self):
        return f"{{gst_start: {self.gst_start}, last_gst_updated: {self.last_gst_updated}}}"

    def get_nav_data(self):
        return self.data


class ADKD4DataManager(ADKDDataManager):

    def __init__(self, svid: int):
        super().__init__(ADKD4, svid)
        self.words_per_type: dict[int, list[ADKD4SingleWord]] = {6: [], 10: []}

    def __repr__(self):
        return f"{self.words_per_type}"

    def add_word(self, word_type: int, full_page: BitArray, gst_page: GST):

        StatusLogger.log_nav_data(self.svid, self.adkd, word_type)

        new_adkd_data = self._get_adkd_data_from_word(full_page, word_type)
        saved_words = self.words_per_type[word_type]

        if saved_words and new_adkd_data == saved_words[-1].data:
            saved_words[-1].last_gst_updated = gst_page
        else:
            saved_words.append(ADKD4SingleWord(gst_page, new_adkd_data))
            if len(saved_words) > 2:
                # Arbitrary number, since these WT change very slowly having 2 of each in memory is enough
                saved_words.pop(0)

    def get_nav_data(self, tag: TagAndInfo):

        nav_data = {6: False, 10: False}
        tag_data_gst_sf_limit = tag.gst_subframe-30*tag.cop.uint

        # Search for the newest word6 and word10 when the tag was received
        for word_type, word_list in self.words_per_type.items():
            for word in word_list:
                if tag_data_gst_sf_limit <= word.gst_start < tag.gst_subframe:
                    nav_data[word_type] = BitArray(word.data)
                elif word.gst_start < tag_data_gst_sf_limit < word.last_gst_updated:
                    nav_data[word_type] = BitArray(word.data)
                    break

        if nav_data[6] and nav_data[10]:
            return ADKD4DataBlock(tag.gst_subframe, nav_data[6] + nav_data[10])
        else:
            return None


class NavigationDataManager:

    def __init__(self):
        """
        The NavigationDataManager is instantiated as part of the receiver. For each page received, it is called to
        extract the relevant navigation data of the page and store it depending on which ADKD authenticates it.

        When a tag requires data, it is called to provide it. When a tag is authenticated, that information is
        transmitted to the NavigationDataManager to mark that data block as authentic.

        It also has a function to log the updated status of the data.
        """
        self.sats_with_auth_ced: set[int] = set()
        self.ttfaf: int | None= None
        self.sats_with_ced: set[int] = set()
        self.ttff: int | None = None
        self.authenticated_data_dict: dict[tuple[int, int, BitArray], AuthenticatedData] = {}

        self.adkd0_data_managers: dict[int, ADKD0DataManager] = {}
        self.adkd4_data_managers: dict[int, ADKD4DataManager] = {}
        for i in range(1, Config.NS+1):
            self.adkd0_data_managers[i] = ADKD0DataManager(i)
            self.adkd4_data_managers[i] = ADKD4DataManager(i)

        self.active_words = set()
        for adkd, words in WORDS_PER_ADKD.items():
            if adkd in Config.ACTIVE_ADKD:
                self.active_words.update(words)
        if Config.DO_REED_SOLOMON_RECOVERY:
            self.active_words.update(REED_SOLOMON_WORDS)

        self.rs_recovery = ReedSolomonRecovery()

    def _get_dummy_data(self, tag: TagAndInfo) -> ADKD0DataBlock | ADKD4DataBlock:
        """
        For dummy tags, the navigation data has to a zero array of the ADKD size.
        """
        adkd = tag.adkd.uint
        nav_data_len = adkd_masks[adkd]['len']
        if adkd == 4:
            nav_data = ADKD4DataBlock(GST(), BitArray(nav_data_len))
        elif adkd == 0 or adkd == 12:
            nav_data = ADKD0DataBlock(GST())
            nav_data.nav_data_stream = BitArray(nav_data_len)
        else:
            logger.warning(f"Dummy tag {tag} for a not implemented ADKD")
            nav_data = None

        return nav_data

    def _get_word_type_and_data(self, full_page: BitArray):
        word_type = full_page[2:8].uint
        word_data = full_page[2:114] + full_page[122:138]
        return word_type, word_data

    def get_data(self, tag: TagAndInfo):
        svid = tag.prn_d.uint
        adkd = tag.adkd.uint
        nav_data = None

        if tag.is_dummy:
            return self._get_dummy_data(tag)

        try:
            if adkd == 0 or adkd == 12:
                nav_data = self.adkd0_data_managers[svid].get_nav_data(tag)
            elif adkd == 4:
                nav_data = self.adkd4_data_managers[svid].get_nav_data(tag)
        except KeyError as e:
            msg = f"Tag {tag.id} authenticating a satellite with PRN_D {e} is not implemented."
            logger.warning(msg)
            nav_data = None
        return nav_data

    def new_tag_verified(self, tag: TagAndInfo):
        if tag.data_id in self.authenticated_data_dict:
            self.authenticated_data_dict[tag.data_id].add_tag(tag)
        else:
            self.authenticated_data_dict[tag.data_id] = AuthenticatedData(tag)

    def load_page(self, page: 'DataFormat'):

        word_type, word_data = self._get_word_type_and_data(page.nav_bits)
        svid = page.svid
        gst_page = page.gst_page

        if word_type not in self.active_words:
            return
        if word_type in WORDS_PER_ADKD[ADKD0]:
            self.adkd0_data_managers[svid].add_word(word_type, word_data, gst_page)
            self._calculate_TTFF()
        elif word_type in WORDS_PER_ADKD[ADKD4]:
            if page.band == GAL_BAND.E5b and word_type == 10:
                """
                According to the ICD 1.1, WT10 can only be retrieved from E1B.
                WT10 can change mid subframe and E5b is transmitted with the wrong value.
                """
                pass
            else:
                self.adkd4_data_managers[svid].add_word(word_type, word_data, gst_page)

        if Config.DO_REED_SOLOMON_RECOVERY:
            self.rs_recovery.add_rs_word(word_type, word_data, svid, gst_page)
            try:
                new_words = self.rs_recovery.recover_words(svid)
            except ReedSolomonRecoveryError as e:
                logger.error(f"Reed Solomon Recovery Error: {e}")
                new_words = {}
            for wt, word_data in new_words.items():
                self.adkd0_data_managers[svid].add_word(wt, word_data, gst_page)

    def _calculate_TTFF(self):
        """
        Calculate the Time To Fist Fix (TTFF) as time for at least 4 satellites to obtain a set of CED words (WT1-5)
        belonging to the same IOD. Theoretically, we should check that these words are not 4 hours old (time of
        applicability as per the Galileo OS SDD), but that case is quite rare.

        The satellites with a full set of CED words are saved in a variable as it could be useful in the future.
        """
        for svid, adkd0_data_manager in self.adkd0_data_managers.items():
            if svid not in self.sats_with_ced and adkd0_data_manager.satellite_has_ced:
                self.sats_with_ced.add(svid)
        if self.ttff is None and len(self.sats_with_ced) >= 4:
            gst_page_end = Config.LAST_GST + 2  # +2 seconds because we have to receive the full page
            self.ttff = (gst_page_end - Config.FIRST_GST).tow
            logger.info(f"First Fix at GST {gst_page_end}")
            logger.info(f"First GST {Config.FIRST_GST}")
            logger.info(f"TTFF {self.ttff} seconds\n")

    def _calculate_TTFAF(self, auth_data: AuthenticatedData):
        """
        Calculate the Time To First Authenticated Fix (TTFAF) as the time for at least 4 satellites to obtain a set of
        CED words (WT1-5, or ADKD0) authenticated. Theoretically, we should check that these words are not 4 hours old
        (time of applicability as per the Galileo OS SDD), but that case is quite rare.
        """
        if auth_data.adkd != 4 and auth_data.prn_d not in self.sats_with_auth_ced:
            self.sats_with_auth_ced.add(auth_data.prn_d)
            if len(self.sats_with_auth_ced) == 4:
                gst_page_end = Config.LAST_GST + 2  # +2 seconds because we have to receive the full page
                self.ttfaf = (gst_page_end - Config.FIRST_GST).tow
                logger.info(f"First Authenticated Fix at GST {gst_page_end}")
                logger.info(f"First GST {Config.FIRST_GST}")
                logger.info(f"TTFAF {self.ttfaf} seconds")
                logger.info(f"TTFF {self.ttff} seconds\n")
                if Config.STOP_AT_FAF:
                    raise StoppedAtFAF(f"Stopped by FAF", self.ttfaf, self.ttff, Config.FIRST_GST.tow, gst_page_end.tow)

    def _clean_old_data(self):
        """
        For adkd0 or adkd12, if there's new data authenticated with a COP > 11, we are sure there's no ADKD12 tag
        pointing to the old data (ADKD12 uses a key 11 subframes after the data is transmitted). Is not perfect, but
        good enough.

        For adkd4 we will do it after the rework.
        """
        for data_manager in self.adkd0_data_managers.values():
            data_blocks = data_manager.adkd0_data_blocks
            if len(data_blocks) >= 2 and data_blocks[-1].last_cop > 11:
                for data_block in list(data_manager.adkd0_data_blocks[:-1]):
                    data_manager.adkd0_data_blocks.remove(data_block)

    def check_authenticated_data(self):
        """
        Called every time a MACK message with a new TESLA key is received after verifying all possible tags.
        Authenticates any data blocks possible (according to tag length)
        """
        logger.info(f"Data authenticated:\n")
        for auth_data in self.authenticated_data_dict.values():
            if auth_data.acc_length >= Config.TAG_LENGTH and auth_data.new_tags:
                auth_data.log_authenticated()
                auth_data.new_tags = False
                self._calculate_TTFAF(auth_data)
        self._clean_old_data()

    def update_navdata_based_on_cop(self, tag: TagAndInfo):
        """
        Called every time a tag is extracted from the MACK message. Checks if the COP of the tag allows to change the
        GST Start of the navigation data blocks.
        """
        if tag.cop.uint > 1 and tag.adkd.uint == 0:
            self.adkd0_data_managers[tag.prn_d.uint].update_gst_start_with_cop(tag)
