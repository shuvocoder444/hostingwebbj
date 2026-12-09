import os
import logging
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import HttpResponseForbidden, Http404, FileResponse
from django.utils import timezone
from django.db.models import Q

from .models import Department, Ticket, TicketMessage, TicketAttachment
from hosting.models import HostingAccount
from domains.models import Domain

logger = logging.getLogger(__name__)


@login_required
def ticket_list_view(request):
    """Client Portal: List user support tickets with status tabs."""
    status_filter = request.GET.get('status', 'all')
    search_q = request.GET.get('q', '').strip()

    qs = Ticket.objects.filter(user=request.user).select_related('department')

    if status_filter == 'open':
        qs = qs.exclude(status=Ticket.Status.CLOSED)
    elif status_filter == 'closed':
        qs = qs.filter(status=Ticket.Status.CLOSED)
    elif status_filter in dict(Ticket.Status.choices):
        qs = qs.filter(status=status_filter)

    if search_q:
        qs = qs.filter(
            Q(ticket_number__icontains=search_q) |
            Q(subject__icontains=search_q)
        )

    all_tickets = list(qs)
    total_count = Ticket.objects.filter(user=request.user).count()
    open_count = Ticket.objects.filter(user=request.user).exclude(status=Ticket.Status.CLOSED).count()
    closed_count = total_count - open_count

    context = {
        'tickets': all_tickets,
        'status_filter': status_filter,
        'search_q': search_q,
        'total_count': total_count,
        'open_count': open_count,
        'closed_count': closed_count,
    }
    return render(request, 'tickets/ticket_list.html', context)


@login_required
def ticket_create_view(request):
    """Client Portal: Open a new support ticket."""
    departments = Department.objects.filter(is_active=True).order_by('order', 'name')
    user_hosting_accounts = HostingAccount.objects.filter(user=request.user).only('id', 'domain', 'username')
    user_domains = Domain.objects.filter(user=request.user).only('id', 'domain_name')

    if request.method == 'POST':
        dept_id = request.POST.get('department_id')
        subject = request.POST.get('subject', '').strip()
        priority = request.POST.get('priority', Ticket.Priority.MEDIUM)
        message_text = request.POST.get('message', '').strip()
        hosting_id = request.POST.get('hosting_id') or None
        domain_id = request.POST.get('domain_id') or None

        if not subject or not message_text:
            messages.error(request, "Please enter both a Subject and Message for your ticket.")
            return render(request, 'tickets/ticket_create.html', {
                'departments': departments,
                'user_hosting_accounts': user_hosting_accounts,
                'user_domains': user_domains,
                'form_data': request.POST,
            })

        department = None
        if dept_id:
            department = Department.objects.filter(id=dept_id, is_active=True).first()

        # Generate unique ticket number
        ticket_number = Ticket.generate_ticket_number()
        while Ticket.objects.filter(ticket_number=ticket_number).exists():
            ticket_number = Ticket.generate_ticket_number()

        ticket = Ticket.objects.create(
            ticket_number=ticket_number,
            user=request.user,
            department=department,
            subject=subject,
            priority=priority if priority in dict(Ticket.Priority.choices) else Ticket.Priority.MEDIUM,
            status=Ticket.Status.OPEN,
            hosting_account_id=hosting_id if hosting_id else None,
            domain_id=domain_id if domain_id else None,
            last_reply_at=timezone.now(),
        )

        # Create first message
        msg = TicketMessage.objects.create(
            ticket=ticket,
            user=request.user,
            is_staff=False,
            message=message_text,
        )

        # Handle file attachments
        files = request.FILES.getlist('attachments')
        for f in files:
            if f.size <= 10 * 1024 * 1024:  # max 10MB per file
                TicketAttachment.objects.create(
                    message=msg,
                    file=f,
                    filename=f.name,
                    file_size=f.size,
                )

        messages.success(request, f"Support ticket #{ticket.ticket_number} created successfully! Our team will respond shortly.")
        return redirect('ticket_detail', ticket_id=ticket.id)

    return render(request, 'tickets/ticket_create.html', {
        'departments': departments,
        'user_hosting_accounts': user_hosting_accounts,
        'user_domains': user_domains,
    })


@login_required
def ticket_detail_view(request, ticket_id):
    """Client Portal: View ticket details and post reply."""
    ticket = get_object_or_404(
        Ticket.objects.select_related('department', 'hosting_account', 'domain', 'user'),
        id=ticket_id
    )

    # Permission check: owner or admin
    if ticket.user != request.user and getattr(request.user, 'role', '') != 'admin' and not request.user.is_staff:
        return HttpResponseForbidden("You do not have permission to view this ticket.")

    if request.method == 'POST':
        action = request.POST.get('action', 'reply')

        if action == 'close':
            ticket.status = Ticket.Status.CLOSED
            ticket.save(update_fields=['status', 'updated_at'])
            messages.info(request, f"Ticket #{ticket.ticket_number} has been closed.")
            return redirect('ticket_detail', ticket_id=ticket.id)

        reply_text = request.POST.get('message', '').strip()
        if not reply_text:
            messages.error(request, "Reply message cannot be empty.")
            return redirect('ticket_detail', ticket_id=ticket.id)

        is_staff_reply = (getattr(request.user, 'role', '') == 'admin' or request.user.is_staff)

        # Post reply
        msg = TicketMessage.objects.create(
            ticket=ticket,
            user=request.user,
            is_staff=is_staff_reply,
            message=reply_text,
        )

        # Update ticket status
        ticket.status = Ticket.Status.ANSWERED if is_staff_reply else Ticket.Status.CUSTOMER_REPLY
        ticket.last_reply_at = timezone.now()
        ticket.save(update_fields=['status', 'last_reply_at', 'updated_at'])

        # Handle attachments
        files = request.FILES.getlist('attachments')
        for f in files:
            if f.size <= 10 * 1024 * 1024:
                TicketAttachment.objects.create(
                    message=msg,
                    file=f,
                    filename=f.name,
                    file_size=f.size,
                )

        messages.success(request, "Your reply has been posted successfully.")
        return redirect('ticket_detail', ticket_id=ticket.id)

    messages_qs = ticket.messages.select_related('user').prefetch_related('attachments').order_by('created_at')

    return render(request, 'tickets/ticket_detail.html', {
        'ticket': ticket,
        'ticket_messages': messages_qs,
    })


@login_required
def ticket_attachment_download_view(request, attachment_id):
    """Download ticket attachment securely."""
    attachment = get_object_or_404(
        TicketAttachment.objects.select_related('message__ticket'),
        id=attachment_id
    )
    ticket = attachment.message.ticket

    # Verify authorization
    if ticket.user != request.user and getattr(request.user, 'role', '') != 'admin' and not request.user.is_staff:
        return HttpResponseForbidden("Access denied.")

    if not attachment.file or not os.path.exists(attachment.file.path):
        raise Http404("Attachment not found.")

    return FileResponse(open(attachment.file.path, 'rb'), as_attachment=True, filename=attachment.filename)


# ─── LIVE SUPPORT CHAT (PER-ACCOUNT PERSISTENT CONVERSATIONS) ────────────────

def _is_admin_user(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_staff or getattr(user, 'role', '') == 'admin'))


def _serialize_chat_msg(m):
    return {
        'id': str(m.id),
        'is_staff': m.is_staff,
        'sender_name': (m.sender.get_full_name() or m.sender.email) if m.sender else ('Support Team' if m.is_staff else 'Client'),
        'message': m.message,
        'is_read': m.is_read,
        'created_at': timezone.localtime(m.created_at).strftime('%b %d, %I:%M %p'),
    }


@login_required
def client_chat_messages_api(request):
    """Return full saved live chat history for the logged-in client account."""
    from django.http import JsonResponse
    from .models import LiveChatMessage

    qs = LiveChatMessage.objects.filter(user=request.user).select_related('sender').order_by('created_at')
    msgs = [_serialize_chat_msg(m) for m in qs]

    if request.GET.get('mark_read') == '1':
        LiveChatMessage.objects.filter(user=request.user, is_staff=True, is_read=False).update(is_read=True)

    unread = LiveChatMessage.objects.filter(user=request.user, is_staff=True, is_read=False).count()
    return JsonResponse({'success': True, 'messages': msgs, 'unread_count': unread})


@login_required
def client_chat_send_api(request):
    """Save a new live chat message from the logged-in client."""
    import json
    from django.http import JsonResponse
    from .models import LiveChatMessage

    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST required'}, status=405)

    text = ''
    if request.content_type and 'application/json' in request.content_type:
        try:
            body = json.loads(request.body.decode('utf-8'))
            text = (body.get('message') or '').strip()
        except Exception:
            pass
    else:
        text = (request.POST.get('message') or '').strip()

    if not text:
        return JsonResponse({'success': False, 'error': 'Message cannot be empty'}, status=400)

    msg = LiveChatMessage.objects.create(
        user=request.user,
        sender=request.user,
        is_staff=False,
        message=text[:2000],
        is_read=False,
    )
    return JsonResponse({'success': True, 'message': _serialize_chat_msg(msg)})


@login_required
def admin_chat_threads_api(request):
    """Admin: List all client accounts with saved chat history, sorted by latest activity."""
    from django.http import JsonResponse
    from django.contrib.auth import get_user_model
    from django.db.models import Max, Count
    from .models import LiveChatMessage

    if not _is_admin_user(request.user):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    User = get_user_model()
    # Get all users who have chat messages, plus recent clients
    chatted_user_ids = (
        LiveChatMessage.objects.values('user')
        .annotate(last_at=Max('created_at'))
        .order_by('-last_at')
    )
    ordered_ids = [row['user'] for row in chatted_user_ids]

    threads = []
    seen = set()
    for uid in ordered_ids:
        u = User.objects.filter(id=uid).first()
        if not u:
            continue
        seen.add(u.id)
        last_msg = LiveChatMessage.objects.filter(user=u).order_by('-created_at').first()
        unread = LiveChatMessage.objects.filter(user=u, is_staff=False, is_read=False).count()
        threads.append({
            'user_id': str(u.id),
            'name': u.get_full_name() or u.email,
            'email': u.email,
            'last_message': (last_msg.message[:65] + '...') if (last_msg and len(last_msg.message) > 65) else (last_msg.message if last_msg else ''),
            'last_at': timezone.localtime(last_msg.created_at).strftime('%b %d, %I:%M %p') if last_msg else '',
            'unread_count': unread,
        })

    # Also include active non-admin clients who haven't chatted yet so admin can initiate chat
    for u in User.objects.filter(is_staff=False).exclude(id__in=seen).order_by('-date_joined')[:30]:
        threads.append({
            'user_id': str(u.id),
            'name': u.get_full_name() or u.email,
            'email': u.email,
            'last_message': 'No messages yet',
            'last_at': '',
            'unread_count': 0,
        })

    total_unread = LiveChatMessage.objects.filter(is_staff=False, is_read=False).count()
    return JsonResponse({'success': True, 'threads': threads, 'total_unread': total_unread})


@login_required
def admin_chat_messages_api(request, user_id):
    """Admin: Load full saved chat history for a specific client account."""
    from django.http import JsonResponse
    from django.contrib.auth import get_user_model
    from .models import LiveChatMessage

    if not _is_admin_user(request.user):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    User = get_user_model()
    client_user = get_object_or_404(User, id=user_id)

    qs = LiveChatMessage.objects.filter(user=client_user).select_related('sender').order_by('created_at')
    msgs = [_serialize_chat_msg(m) for m in qs]

    # Mark client messages as read by admin
    LiveChatMessage.objects.filter(user=client_user, is_staff=False, is_read=False).update(is_read=True)

    return JsonResponse({
        'success': True,
        'client': {
            'user_id': str(client_user.id),
            'name': client_user.get_full_name() or client_user.email,
            'email': client_user.email,
        },
        'messages': msgs,
    })


@login_required
def admin_chat_send_api(request, user_id):
    """Admin: Send a live chat reply to a specific client account."""
    import json
    from django.http import JsonResponse
    from django.contrib.auth import get_user_model
    from .models import LiveChatMessage

    if not _is_admin_user(request.user):
        return JsonResponse({'success': False, 'error': 'Permission denied'}, status=403)

    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST required'}, status=405)

    User = get_user_model()
    client_user = get_object_or_404(User, id=user_id)

    text = ''
    if request.content_type and 'application/json' in request.content_type:
        try:
            body = json.loads(request.body.decode('utf-8'))
            text = (body.get('message') or '').strip()
        except Exception:
            pass
    else:
        text = (request.POST.get('message') or '').strip()

    if not text:
        return JsonResponse({'success': False, 'error': 'Message cannot be empty'}, status=400)

    msg = LiveChatMessage.objects.create(
        user=client_user,
        sender=request.user,
        is_staff=True,
        message=text[:2000],
        is_read=False,
    )
    return JsonResponse({'success': True, 'message': _serialize_chat_msg(msg)})
