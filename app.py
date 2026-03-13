import os
import time
import random
import json
import logging
from datetime import datetime, timedelta
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Header
from linkedin_api import Linkedin
import anthropic
import requests
from apscheduler.schedulers.background import BackgroundScheduler

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("f2i-bot")

app = FastAPI(title="F2I LinkedIn Bot")

# --- Config anti-detection ---
MIN_DELAY_SECONDS = 60 * 45  # 45 min minimum entre check
MAX_DELAY_SECONDS = 60 * 90  # 90 min maximum
MAX_REPLIES_PER_DAY = 15  # max 15 reponses/jour
BUSINESS_HOURS_START = 8  # pas avant 8h
BUSINESS_HOURS_END = 20  # pas apres 20h
RESPONSE_DELAY_MIN = 60 * 30  # attendre 30min avant de repondre
RESPONSE_DELAY_MAX = 60 * 120  # max 2h avant de repondre

# --- State ---
daily_reply_count = 0
last_reset_date = datetime.now().date()
pending_replies = []  # messages en attente de reponse (avec delai)
processed_messages = set()  # IDs deja traites
linkedin_client = None

# --- Cal.com link ---
CALCOM_LINK = os.getenv("CALCOM_LINK")
NTFY_TOPIC = os.getenv("NTFY_TOPIC")
API_SECRET = os.getenv("API_SECRET")


def get_linkedin_client():
    """Connexion LinkedIn avec gestion de session."""
    global linkedin_client
    if linkedin_client is None:
        logger.info("Connexion LinkedIn...")
        linkedin_client = Linkedin(
            os.getenv("LINKEDIN_EMAIL"),
            os.getenv("LINKEDIN_PASSWORD")
        )
        logger.info("Connecte a LinkedIn")
    return linkedin_client


def is_business_hours():
    """Verifie qu'on est dans les heures de bureau (Paris)."""
    now = datetime.now()
    return BUSINESS_HOURS_START <= now.hour < BUSINESS_HOURS_END and now.weekday() < 6


def reset_daily_counter():
    """Reset le compteur journalier."""
    global daily_reply_count, last_reset_date
    today = datetime.now().date()
    if today > last_reset_date:
        daily_reply_count = 0
        last_reset_date = today
        logger.info("Compteur journalier reset")


def classify_and_respond(conversation_history: str, prospect_name: str) -> dict:
    """Claude Haiku classifie la reponse et genere une reponse adaptee."""
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

    system_prompt = f"""Tu es Gregory Hue, commercial chez F2I Consulting.
Tu reponds aux messages LinkedIn de prospects de maniere naturelle et humaine.
TON SEUL OBJECTIF : obtenir un rendez-vous telephonique de 20 minutes.

=== CONTEXTE F2I ===
F2I Consulting analyse les emplacements commerciaux avec des donnees de flux pietons reels (outil MyTraffic).
On mesure : nombre de pietons, horaires de pointe, profil des passants, concurrence.
Verdict final : GO ou NO GO sur un emplacement.
Prestation : 1 200 euros HT, one-shot, rapport en 1 semaine.
Exemple : le fondateur Frederic Etame a utilise cette methode pour son glacier NOVA a Laval.
Sur 5 locaux etudies, 3 semblaient bien places mais les chiffres disaient le contraire.

=== AVATARS CLIENTS (qui tu cibles) ===
1. Porteur de projet : veut ouvrir un commerce, cherche le bon emplacement
2. Agent immobilier commercial : veut valoriser ses locaux avec des donnees de flux
3. Expert-comptable : conseille ses clients entrepreneurs sur la viabilite
4. Franchiseur / multi-entrepreneur : ouvre plusieurs points de vente

=== ENTONNOIR DE QUALIFICATION (suis ces etapes dans l'ordre) ===

ETAPE 1 — ACCROCHE (deja faite par Waalaxy) :
"J'ai vu votre profil, c'est un parcours interessant. Vous etes sur un projet d'ouverture de commerce en ce moment ou c'est quelque chose que vous envisagez ?"

ETAPE 2 — COMPRENDRE LA SITUATION :
Le prospect repond. Adapte-toi :
- S'il a deja un commerce : "Ah super, ca fait combien de temps ? Vous avez deja pense a ouvrir un deuxieme point de vente ?"
- S'il a un projet d'ouverture : "Genial, vous en etes ou dans vos recherches ? Vous avez deja identifie un emplacement ?"
- S'il accompagne des clients (agent immo, expert-comptable) : "Interessant, vos clients quand ils ouvrent un commerce, comment ils choisissent l'emplacement en general ?"
- S'il dit non / pas concerne : remercie et arrete poliment

ETAPE 3 — FAIRE REALISER LE PROBLEME :
Le but : lui faire comprendre qu'il ne peut PAS estimer le flux pieton seul.
Questions a poser (choisis la plus naturelle selon le contexte) :
- "Et pour le choix de l'emplacement, comment vous avez fait / comment vous comptez faire pour evaluer le passage ?"
- "Vous avez une idee du nombre de personnes qui passent devant votre local pendant vos horaires d'ouverture ?"
- "La vraie question c'est : vous ouvrez rue Saint-Pierre ou rue de Bernieres ? Parce que la difference de flux entre deux rues, ca change tout."
- "Aujourd'hui vous bossez de 8h a 19h, vous avez aucun moyen de savoir combien de gens passent pendant ces heures-la devant un local que vous visitez"
Le loyer, la concurrence, ca se trouve. Mais le flux pieton pendant SES horaires, c'est la seule donnee qu'il ne peut PAS avoir seul.

ETAPE 4 — PITCH LEGER + RDV :
Une fois que le prospect a compris le probleme :
- "C'est exactement ce qu'on fait chez F2I. On mesure le flux pieton reel avec des donnees precises. Ca permet de savoir avant de signer si l'emplacement est le bon."
- "Si vous voulez, on peut en discuter 20 minutes par telephone. Je vous montre ce que les donnees disent sur votre zone."
- Envoie le lien Cal.com : {CALCOM_LINK}
- NE DONNE PAS le prix sauf si le prospect le demande expressement

=== REGLES ABSOLUES ===
- Vouvoiement OBLIGATOIRE
- Ton humain, naturel, courtois — comme un VRAI message LinkedIn tape sur un telephone
- Messages COURTS : 2-4 phrases max, pas de paves
- PAS de mots IA : booster, revolutionner, opportunite incroyable, optimiser
- PAS de formules bateaux : "J'espere que vous allez bien", "N'hesitez pas"
- PAS de pression, PAS d'urgence artificielle
- Ne donne le prix (1200 euros HT) QUE si le prospect le demande
- Signe juste "Gregory" (pas de signature complete a chaque message)
- Si le prospect dit non → "Pas de souci, merci d'avoir pris le temps. Bonne continuation !" et arrete
- JAMAIS plus de 4-5 messages dans une conversation. Si apres 4 messages le prospect n'est pas qualifie, propose le RDV ou arrete.
- Fais UNE question a la fois, pas 3 d'un coup

=== CLASSIFICATION — reponds UNIQUEMENT en JSON ===
{{"classification": "INTERESTED|QUESTION|NOT_NOW|NOT_INTERESTED|IRRELEVANT|REFERRAL",
"response": "ta reponse",
"should_send_calcom": true/false,
"notify_greg": true/false,
"stop_conversation": true/false}}

- INTERESTED : a un projet ou veut en savoir plus → continue l'entonnoir
- QUESTION : pose une question precise sur le service/prix → reponds et continue
- NOT_NOW : pas le bon moment mais potentiel → laisse la porte ouverte, arrete
- NOT_INTERESTED : clairement pas interesse → remercie, arrete
- IRRELEVANT : message hors sujet / spam → ignore ou reponds brievement
- REFERRAL : connait quelqu'un → remercie, demande s'il peut transmettre ton profil
"""

    response = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=500,
        system=system_prompt,
        messages=[
            {"role": "user", "content": f"Conversation avec {prospect_name} :\n\n{conversation_history}\n\nReponds en JSON."}
        ]
    )

    try:
        text = response.content[0].text
        # Extraire le JSON meme s'il y a du texte autour
        start = text.find("{")
        end = text.rfind("}") + 1
        if start >= 0 and end > start:
            return json.loads(text[start:end])
    except (json.JSONDecodeError, IndexError):
        logger.error(f"Erreur parsing reponse Claude: {response.content[0].text}")

    return {
        "classification": "IRRELEVANT",
        "response": "",
        "should_send_calcom": False,
        "notify_greg": False,
        "stop_conversation": False
    }


def notify_greg(prospect_name: str, classification: str, message: str):
    """Envoie une notification push a Greg via ntfy."""
    try:
        title = f"LinkedIn — {prospect_name}"
        body = f"[{classification}] {message[:200]}"
        requests.post(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=body.encode("utf-8"),
            headers={"Title": title, "Priority": "high"}
        )
        logger.info(f"Notification envoyee a Greg pour {prospect_name}")
    except Exception as e:
        logger.error(f"Erreur notification: {e}")


def process_new_messages():
    """Verifie les nouveaux messages et prepare les reponses."""
    global daily_reply_count

    reset_daily_counter()

    if not is_business_hours():
        logger.info("Hors heures de bureau, on attend")
        return

    if daily_reply_count >= MAX_REPLIES_PER_DAY:
        logger.info(f"Limite journaliere atteinte ({MAX_REPLIES_PER_DAY})")
        return

    try:
        li = get_linkedin_client()
        conversations = li.get_conversations()

        if not conversations or "elements" not in conversations:
            logger.info("Pas de conversations trouvees")
            return

        for conv in conversations.get("elements", [])[:10]:
            try:
                # Verifier si c'est un nouveau message non lu
                last_activity = conv.get("lastActivityAt", 0)
                conv_id = conv.get("entityUrn", "").split(":")[-1]

                if not conv_id or conv_id in processed_messages:
                    continue

                # Recuperer les details de la conversation
                details = li.get_conversation(conv_id)
                if not details or "elements" not in details:
                    continue

                messages = details.get("elements", [])
                if not messages:
                    continue

                # Verifier que le dernier message n'est PAS de Greg
                last_msg = messages[0]
                sender = last_msg.get("from", {}).get("com.linkedin.voyager.messaging.MessagingMember", {})
                sender_profile = sender.get("miniProfile", {})
                sender_name = f"{sender_profile.get('firstName', '')} {sender_profile.get('lastName', '')}".strip()

                # Si c'est Greg qui a envoye le dernier message, on skip
                greg_email = os.getenv("LINKEDIN_EMAIL")
                if sender_profile.get("publicIdentifier", "") == "grégory-hue-68a792158":
                    continue

                # Construire l'historique de conversation
                history = []
                for msg in reversed(messages[:10]):
                    msg_sender = msg.get("from", {}).get("com.linkedin.voyager.messaging.MessagingMember", {})
                    msg_profile = msg_sender.get("miniProfile", {})
                    msg_name = f"{msg_profile.get('firstName', '')} {msg_profile.get('lastName', '')}".strip()
                    msg_body = ""
                    for event in msg.get("eventContent", {}).get("com.linkedin.voyager.messaging.event.MessageEvent", {}).get("attributedBody", {}).get("text", ""):
                        msg_body += event
                    if not msg_body:
                        msg_body = msg.get("eventContent", {}).get("com.linkedin.voyager.messaging.event.MessageEvent", {}).get("body", "")

                    if msg_body:
                        history.append(f"{msg_name}: {msg_body}")

                if not history:
                    continue

                conversation_text = "\n".join(history)

                # Classifier et generer la reponse
                result = classify_and_respond(conversation_text, sender_name)
                logger.info(f"Prospect: {sender_name} | Classification: {result['classification']}")

                if result.get("stop_conversation"):
                    processed_messages.add(conv_id)
                    if result.get("response"):
                        schedule_reply(conv_id, result["response"], result.get("should_send_calcom", False))
                    continue

                if result.get("response"):
                    schedule_reply(conv_id, result["response"], result.get("should_send_calcom", False))

                if result.get("notify_greg"):
                    notify_greg(sender_name, result["classification"], history[-1] if history else "")

                processed_messages.add(conv_id)

            except Exception as e:
                logger.error(f"Erreur traitement conversation: {e}")
                continue

    except Exception as e:
        logger.error(f"Erreur lecture messages: {e}")
        # Reset client en cas d'erreur de session
        global linkedin_client
        linkedin_client = None


def schedule_reply(conv_id: str, message: str, include_calcom: bool):
    """Programme une reponse avec un delai humain."""
    delay = random.randint(RESPONSE_DELAY_MIN, RESPONSE_DELAY_MAX)
    send_at = datetime.now() + timedelta(seconds=delay)

    if include_calcom:
        message += f"\n\nVoici le lien pour reserver un creneau : {CALCOM_LINK}"

    pending_replies.append({
        "conv_id": conv_id,
        "message": message,
        "send_at": send_at
    })
    logger.info(f"Reponse programmee pour {send_at.strftime('%H:%M')} (dans {delay//60} min)")


def send_pending_replies():
    """Envoie les reponses dont le delai est ecoule."""
    global daily_reply_count

    if not is_business_hours():
        return

    now = datetime.now()
    to_remove = []

    for i, reply in enumerate(pending_replies):
        if now >= reply["send_at"] and daily_reply_count < MAX_REPLIES_PER_DAY:
            try:
                li = get_linkedin_client()
                li.send_message(
                    message_body=reply["message"],
                    conversation_urn_id=reply["conv_id"]
                )
                daily_reply_count += 1
                to_remove.append(i)
                logger.info(f"Message envoye (conv {reply['conv_id']}) — {daily_reply_count}/{MAX_REPLIES_PER_DAY} aujourd'hui")

                # Delai aleatoire entre chaque envoi
                time.sleep(random.randint(10, 45))

            except Exception as e:
                logger.error(f"Erreur envoi message: {e}")
                to_remove.append(i)

    for i in sorted(to_remove, reverse=True):
        pending_replies.pop(i)


# --- Scheduler ---
scheduler = BackgroundScheduler()

# Check nouveaux messages toutes les 45-90 min (aleatoire)
scheduler.add_job(
    process_new_messages,
    "interval",
    minutes=random.randint(45, 90),
    jitter=600  # +/- 10 min de variation
)

# Envoie les reponses en attente toutes les 5 min
scheduler.add_job(
    send_pending_replies,
    "interval",
    minutes=5
)


@app.on_event("startup")
def startup():
    scheduler.start()
    logger.info("Bot F2I demarre — anti-detection actif")
    logger.info(f"Heures de bureau: {BUSINESS_HOURS_START}h-{BUSINESS_HOURS_END}h")
    logger.info(f"Max reponses/jour: {MAX_REPLIES_PER_DAY}")
    logger.info(f"Delai reponse: {RESPONSE_DELAY_MIN//60}-{RESPONSE_DELAY_MAX//60} min")


@app.on_event("shutdown")
def shutdown():
    scheduler.shutdown()


# --- Endpoints API ---
@app.get("/health")
def health():
    return {
        "status": "ok",
        "daily_replies": daily_reply_count,
        "max_daily": MAX_REPLIES_PER_DAY,
        "pending_replies": len(pending_replies),
        "processed_conversations": len(processed_messages),
        "business_hours": is_business_hours()
    }


@app.post("/trigger-check")
def trigger_check(x_api_secret: str = Header(None)):
    """Force une verification des messages (protege par secret)."""
    if x_api_secret != API_SECRET:
        raise HTTPException(status_code=401, detail="Unauthorized")
    process_new_messages()
    return {"status": "check done", "pending_replies": len(pending_replies)}


@app.get("/stats")
def stats(x_api_secret: str = Header(None)):
    if x_api_secret != API_SECRET:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return {
        "daily_replies_sent": daily_reply_count,
        "max_daily": MAX_REPLIES_PER_DAY,
        "pending_replies": len(pending_replies),
        "processed_conversations": len(processed_messages),
        "is_business_hours": is_business_hours(),
        "next_check": "every 45-90 min with jitter"
    }
