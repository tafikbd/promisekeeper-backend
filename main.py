from datetime import datetime, timezone, timedelta
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession
from app.config import settings
from app.db import Base, engine, get_db
from app.models import User, Promise, PromiseEvent, Contact, Notification, Reminder, Session
from app.auth import current_user, exchange_init_data
from app.schemas import AuthExchange, PromiseCreate, PromiseAction, CounterAction, RenegotiateAction

@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()

app = FastAPI(title="PromiseKeeper API", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[settings.allowed_origin] if settings.allowed_origin != "*" else ["*"],
                   allow_credentials=False, allow_methods=["GET","POST","PATCH","DELETE","OPTIONS"],
                   allow_headers=["Content-Type","X-Session-Token","X-Cron-Secret","X-Telegram-Bot-Api-Secret-Token"])

def event(db, promise, actor, action, old, new, payload=None):
    db.add(PromiseEvent(promise_id=promise.id, actor_id=actor.id if actor else None,
                        action=action, from_state=old, to_state=new, payload=payload or {}))

async def owned_promise(db, pid, user):
    p = await db.scalar(select(Promise).where(Promise.id == pid, Promise.deleted_at.is_(None),
                         or_(Promise.owner_id == user.id, Promise.promisee_id == user.id)))
    if not p:
        raise HTTPException(404, "promise_not_found")
    return p

@app.get("/api/health")
async def health():
    return {"status":"ok","service":"promisekeeper-api","version":"1.0.0"}

@app.get("/api/version")
async def version():
    return {"version":"1.0.0","api":"PromiseKeeper"}

@app.post("/api/auth/exchange")
async def auth_exchange(body: AuthExchange, db: AsyncSession = Depends(get_db)):
    return await exchange_init_data(body.init_data, db)

@app.post("/api/auth/logout")
async def logout(user: User = Depends(current_user), token: str = Header(default="", alias="X-Session-Token"), db: AsyncSession = Depends(get_db)):
    import hashlib
    row = await db.scalar(select(Session).where(Session.token_hash == hashlib.sha256(token.encode()).hexdigest()))
    if row:
        row.revoked_at = datetime.now(timezone.utc)
        await db.commit()
    return {"ok": True}

@app.get("/api/users/me")
async def me(user: User = Depends(current_user)):
    return {"id":user.id,"telegram_id":user.telegram_id,"first_name":user.first_name,"username":user.username,"language":user.language,"timezone":user.timezone}

@app.patch("/api/users/me")
async def update_me(body: dict, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if "language" in body and body["language"] in ("en","bn"): user.language = body["language"]
    if "timezone" in body and isinstance(body["timezone"], str) and len(body["timezone"]) <= 64: user.timezone = body["timezone"]
    await db.commit()
    return await me(user)

@app.post("/api/promises")
async def create_promise(body: PromiseCreate, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    now = datetime.now(timezone.utc)
    if body.deadline.tzinfo is None: raise HTTPException(422, "deadline_must_include_timezone")
    if body.deadline <= now: raise HTTPException(422, "deadline_must_be_in_future")
    if body.type == "personal":
        if body.promisee_id is not None: raise HTTPException(422, "personal_promise_must_not_have_promisee")
        state, pending = "active", None
    else:
        if not body.promisee_id or body.promisee_id == user.id: raise HTTPException(422, "valid_promisee_required")
        other = await db.get(User, body.promisee_id)
        if not other or other.deleted_at: raise HTTPException(404, "promisee_not_found")
        contact = await db.scalar(select(Contact).where(Contact.owner_id == user.id, Contact.contact_user_id == other.id, Contact.status == "accepted"))
        blocked = await db.scalar(select(Contact).where(Contact.owner_id == other.id, Contact.contact_user_id == user.id, Contact.status == "blocked"))
        if not contact or blocked: raise HTTPException(403, "accepted_contact_required")
        state, pending = "proposed", other.id
    p = Promise(owner_id=user.id, promisee_id=body.promisee_id, promise_type=body.type, title=body.title.strip(),
                description=body.description, deadline=body.deadline, state=state, pending_actor_id=pending)
    db.add(p); await db.flush()
    event(db,p,user,"created",None,state,{"title":p.title})
    if state == "active":
        db.add(Reminder(promise_id=p.id, recipient_id=user.id, kind="initial", scheduled_at=max(now, body.deadline-timedelta(minutes=15))))
    db.add(Notification(user_id=user.id,kind="promise_created",title="Promise created",body=p.title,data={"promise_id":p.id}))
    await db.commit()
    return {"id":p.id,"state":p.state,"title":p.title,"deadline":p.deadline,"version":p.version}

@app.get("/api/promises")
async def list_promises(state: str | None = None, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    q = select(Promise).where(Promise.deleted_at.is_(None), or_(Promise.owner_id==user.id,Promise.promisee_id==user.id)).order_by(Promise.deadline.asc())
    if state: q = q.where(Promise.state==state)
    rows = (await db.scalars(q)).all()
    return [{"id":p.id,"type":p.promise_type,"title":p.title,"description":p.description,"deadline":p.deadline,"state":p.state,"owner_id":p.owner_id,"promisee_id":p.promisee_id,"version":p.version} for p in rows]

@app.get("/api/promises/{pid}")
async def get_promise(pid: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    p=await owned_promise(db,pid,user)
    ev=(await db.scalars(select(PromiseEvent).where(PromiseEvent.promise_id==pid).order_by(PromiseEvent.created_at))).all()
    return {"id":p.id,"type":p.promise_type,"title":p.title,"description":p.description,"deadline":p.deadline,"state":p.state,"owner_id":p.owner_id,"promisee_id":p.promisee_id,"pending_actor_id":p.pending_actor_id,"version":p.version,
            "events":[{"action":e.action,"actor_id":e.actor_id,"from":e.from_state,"to":e.to_state,"payload":e.payload,"created_at":e.created_at} for e in ev]}

async def transition(pid, action, body, user, db):
    p=await owned_promise(db,pid,user)
    if body.version is not None and body.version != p.version: raise HTTPException(409,"version_conflict")
    old=p.state; now=datetime.now(timezone.utc)
    other_id=p.promisee_id if user.id==p.owner_id else p.owner_id
    if action=="accept":
        if p.state!="proposed" or p.pending_actor_id!=user.id: raise HTTPException(409,"invalid_transition")
        p.state="active"; p.pending_actor_id=None
        db.add(Reminder(promise_id=p.id,recipient_id=p.owner_id,kind="initial",scheduled_at=max(now,p.deadline-timedelta(minutes=15))))
        if p.promisee_id: db.add(Reminder(promise_id=p.id,recipient_id=p.promisee_id,kind="initial",scheduled_at=max(now,p.deadline-timedelta(minutes=15))))
    elif action=="decline":
        if p.state!="proposed" or p.pending_actor_id!=user.id: raise HTTPException(409,"invalid_transition")
        p.state="declined"; p.pending_actor_id=None
    elif action=="claim-done":
        if p.state not in ("active","overdue") or user.id!=p.owner_id: raise HTTPException(409,"invalid_transition")
        p.state="claimed_done"; p.pending_actor_id=other_id
    elif action=="confirm":
        if p.state!="claimed_done" or p.pending_actor_id!=user.id: raise HTTPException(409,"invalid_transition")
        p.state="confirmed"; p.pending_actor_id=None
    elif action=="dispute":
        if p.state!="claimed_done" or p.pending_actor_id!=user.id: raise HTTPException(409,"invalid_transition")
        p.state="disputed"; p.pending_actor_id=p.owner_id
    elif action=="cancel":
        if p.promise_type=="person" and p.state not in ("proposed","countered"): raise HTTPException(409,"mutual_release_required")
        if p.state in ("confirmed","missed","released","cancelled","declined"): raise HTTPException(409,"terminal_state")
        p.state="cancelled"; p.pending_actor_id=None
    elif action=="mark-missed":
        if p.promise_type!="person" or p.state!="overdue" or user.id!=p.promisee_id: raise HTTPException(409,"invalid_transition")
        p.state="missed"; p.pending_actor_id=None
    elif action=="self-missed":
        if p.promise_type!="personal" or p.state!="overdue" or user.id!=p.owner_id: raise HTTPException(409,"invalid_transition")
        p.state="missed"; p.pending_actor_id=None
    elif action=="renegotiate":
        if p.state not in ("active","overdue") or user.id not in (p.owner_id,p.promisee_id): raise HTTPException(409,"invalid_transition")
        if not isinstance(body, RenegotiateAction): raise HTTPException(422,"deadline_required")
        p.previous_state=p.state; p.pending_terms={"deadline":body.deadline.isoformat(),"note":body.note}; p.state="renegotiating"; p.pending_actor_id=other_id
    elif action=="accept-renegotiation":
        if p.state!="renegotiating" or p.pending_actor_id!=user.id: raise HTTPException(409,"invalid_transition")
        p.deadline=datetime.fromisoformat(p.pending_terms["deadline"]); p.state="overdue" if p.deadline<=now else "active"; p.pending_terms=None;p.pending_actor_id=None;p.previous_state=None
    elif action=="reject-renegotiation":
        if p.state!="renegotiating" or p.pending_actor_id!=user.id: raise HTTPException(409,"invalid_transition")
        p.state=p.previous_state or "active";p.pending_terms=None;p.pending_actor_id=None;p.previous_state=None
    else: raise HTTPException(404,"action_not_implemented")
    p.version += 1; p.updated_at=now
    event(db,p,user,action,old,p.state,{"note":getattr(body,"note","")})
    if p.state in ("confirmed","missed","released","cancelled","declined"):
        reminders=(await db.scalars(select(Reminder).where(Reminder.promise_id==p.id,Reminder.sent_at.is_(None),Reminder.cancelled_at.is_(None)))).all()
        for r in reminders: r.cancelled_at=now
    recipient=other_id
    if recipient:
        db.add(Notification(user_id=recipient,kind="promise_update",title="Promise updated",body=p.title,data={"promise_id":p.id,"action":action}))
    await db.commit()
    return {"id":p.id,"state":p.state,"version":p.version}

@app.post("/api/promises/{pid}/actions/{action}")
async def promise_action(pid: str, action: str, body: PromiseAction, user: User=Depends(current_user), db: AsyncSession=Depends(get_db)):
    return await transition(pid,action,body,user,db)

@app.post("/api/promises/{pid}/renegotiate")
async def renegotiate(pid: str, body: RenegotiateAction, user: User=Depends(current_user), db: AsyncSession=Depends(get_db)):
    if body.deadline.tzinfo is None or body.deadline <= datetime.now(timezone.utc): raise HTTPException(422,"valid_future_deadline_required")
    return await transition(pid,"renegotiate",body,user,db)

@app.post("/api/promises/{pid}/counter")
async def counter(pid: str, body: CounterAction, user: User=Depends(current_user), db: AsyncSession=Depends(get_db)):
    p=await owned_promise(db,pid,user)
    if p.state not in ("proposed","countered") or p.pending_actor_id!=user.id: raise HTTPException(409,"invalid_transition")
    if p.counter_depth>=settings.max_counter_depth: raise HTTPException(409,"counter_limit_reached")
    old=p.state;p.state="countered";p.counter_depth+=1;p.pending_terms={"deadline":body.deadline.isoformat(),"note":body.note};p.pending_actor_id=p.owner_id if user.id==p.promisee_id else p.promisee_id;p.version+=1
    event(db,p,user,"counter",old,p.state,{"deadline":body.deadline.isoformat(),"note":body.note})
    await db.commit()
    return {"id":p.id,"state":p.state,"version":p.version}

@app.post("/api/promises/{pid}/accept-counter")
async def accept_counter(pid: str, body: PromiseAction, user: User=Depends(current_user), db: AsyncSession=Depends(get_db)):
    p=await owned_promise(db,pid,user)
    if p.state!="countered" or p.pending_actor_id!=user.id: raise HTTPException(409,"invalid_transition")
    old=p.state;p.deadline=datetime.fromisoformat(p.pending_terms["deadline"]);p.pending_terms=None;p.state="active";p.pending_actor_id=None;p.version+=1
    event(db,p,user,"accept_counter",old,p.state)
    for uid in (p.owner_id,p.promisee_id):
        db.add(Reminder(promise_id=p.id,recipient_id=uid,kind="initial",scheduled_at=max(datetime.now(timezone.utc),p.deadline-timedelta(minutes=15))))
    await db.commit()
    return {"id":p.id,"state":p.state,"version":p.version}

@app.post("/api/promises/{pid}/reject-counter")
async def reject_counter(pid: str, body: PromiseAction, user: User=Depends(current_user), db: AsyncSession=Depends(get_db)):
    p=await owned_promise(db,pid,user)
    if p.state!="countered" or p.pending_actor_id!=user.id: raise HTTPException(409,"invalid_transition")
    old=p.state;p.state="proposed";p.pending_terms=None;p.pending_actor_id=p.promisee_id;p.version+=1
    event(db,p,user,"reject_counter",old,p.state);await db.commit()
    return {"id":p.id,"state":p.state,"version":p.version}

@app.get("/api/notifications")
async def notifications(user: User=Depends(current_user), db: AsyncSession=Depends(get_db)):
    rows=(await db.scalars(select(Notification).where(Notification.user_id==user.id).order_by(Notification.created_at.desc()).limit(100))).all()
    return [{"id":n.id,"kind":n.kind,"title":n.title,"body":n.body,"data":n.data,"read_at":n.read_at,"created_at":n.created_at} for n in rows]

@app.post("/api/notifications/{nid}/read")
async def read_notification(nid: str, user: User=Depends(current_user), db: AsyncSession=Depends(get_db)):
    n=await db.scalar(select(Notification).where(Notification.id==nid,Notification.user_id==user.id))
    if not n: raise HTTPException(404,"notification_not_found")
    n.read_at=datetime.now(timezone.utc);await db.commit();return {"ok":True}

@app.get("/api/activity")
async def activity(user: User=Depends(current_user), db: AsyncSession=Depends(get_db)):
    pids=select(Promise.id).where(or_(Promise.owner_id==user.id,Promise.promisee_id==user.id))
    rows=(await db.scalars(select(PromiseEvent).where(PromiseEvent.promise_id.in_(pids)).order_by(PromiseEvent.created_at.desc()).limit(100))).all()
    return [{"id":e.id,"promise_id":e.promise_id,"action":e.action,"actor_id":e.actor_id,"created_at":e.created_at,"payload":e.payload} for e in rows]

@app.post("/api/reminders/tick")
async def reminders_tick(x_cron_secret: str | None = Header(default=None,alias="X-Cron-Secret"), db: AsyncSession=Depends(get_db)):
    if not x_cron_secret or x_cron_secret != settings.cron_secret: raise HTTPException(401,"cron_unauthorized")
    now=datetime.now(timezone.utc)
    due=(await db.scalars(select(Promise).where(Promise.state=="active",Promise.deadline<=now,Promise.deleted_at.is_(None)))).all()
    for p in due:
        old=p.state;p.state="overdue";p.version+=1;event(db,p,None,"deadline_overdue",old,"overdue")
        for uid in (p.owner_id,p.promisee_id):
            if uid: db.add(Notification(user_id=uid,kind="promise_overdue",title="Promise is overdue",body=p.title,data={"promise_id":p.id}))
    pending=(await db.scalars(select(Reminder).where(Reminder.scheduled_at<=now,Reminder.sent_at.is_(None),Reminder.cancelled_at.is_(None)).limit(100))).all()
    # Reminder delivery is intentionally handled by the outbox worker added with the bot/webhook deployment.
    await db.commit()
    return {"ok":True,"overdue_updated":len(due),"reminders_due":len(pending),"delivery":"pending_worker"}

@app.get("/api/reminders/status")
async def reminder_status(user: User=Depends(current_user), db: AsyncSession=Depends(get_db)):
    count=await db.scalar(select(Reminder.id).where(Reminder.recipient_id==user.id,Reminder.sent_at.is_(None),Reminder.cancelled_at.is_(None)).limit(1))
    return {"has_pending": bool(count)}
