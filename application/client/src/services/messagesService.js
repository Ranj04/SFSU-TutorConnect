/**
 * messagesService.js
 * ------------------
 * Handles sending and retrieving messages between students and tutors.
 * Read operations may use localStorage when the backend is unavailable.
 *
 * Contributors: Ranjiv Jithendran, Dhvanil Bhagat
 */
import { sendMessage, getConversations } from './api';
import { initializeSeedData } from '../data/seedData';

/**
 * Send a message to a tutor
 * A send is successful only when the backend confirms delivery.
 */
export async function sendTutorMessage(messageData) {
  const user = JSON.parse(localStorage.getItem('user') || '{}');
  if (!user.id) {
    throw new Error('User not authenticated');
  }

  const response = await sendMessage({
    sender_user_id: user.id,
    recipient_user_id: messageData.recipientUserId || 1,
    posting_id: messageData.postingId,
    message_text: messageData.messageText,
    contact_info: messageData.contactEmail,
  });
  return response.data;
}

/**
 * Get all messages for dashboard
 * Tries backend API first, falls back to localStorage
 */
export async function getUserMessages() {
  try {
    // Try backend API
    const user = JSON.parse(localStorage.getItem('user') || '{}');
    if (user.id) {
      const response = await getConversations(user.id);
      // Map backend format to frontend format
      return response.conversations.map((conv, idx) => ({
        id: idx + 1,
        postingId: conv.posting_id,
        postingTitle: conv.posting_title || conv.partner_name,
        messageText: conv.last_message,
        contactEmail: user.email || 'user@sfsu.edu',
        sentAt: conv.last_message_time,
        timestamp: conv.last_message_time,
        createdAt: new Date(conv.last_message_time).toLocaleString(),
      }));
    }
  } catch (error) {
    console.warn('Backend API unavailable, using localStorage:', error);
  }
  
  // Fallback to localStorage
  initializeSeedData();
  return JSON.parse(localStorage.getItem('messages') || '[]');
}

