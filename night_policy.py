"""Current bridge bedtime policy, independent of legacy version flags."""
import cognitive
import homestead
import knowledge


def mode(s,profile,locked,forecast):
    now=s["time"]
    home=s["location"]=="FarmHouse"
    if home:
        if now>=cognitive.SLEEP_AT:
            return "sleep"
        return "wait_home" if locked else None
    if locked or now>=cognitive.SLEEP_AT:
        return "return"
    if profile is not None:
        path,router=forecast()
        if knowledge.minutes(now)>=homestead.home_cutoff(s,path,router=router):
            return "return"
    return None
